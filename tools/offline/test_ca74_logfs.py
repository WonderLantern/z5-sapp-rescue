"""Host test of ca74_logfs.c (the SAPPLOG.BIN locator): builds FAT16, FAT32 and exFAT card images in memory,
compiles the locator with the host C compiler and checks the sector list it returns, and its refusals.

Run where `cc` exists (the z5-qemu-noble WSL distro):
    python3 -B research/sapp-recovery/test_ca74_logfs.py
The images follow the FAT/exFAT layouts by hand (no mkfs available offline), so this proves the parser against our
reading of the formats; on a real card a mismatch can only end in "not found / marker" (nothing written).
"""
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ca74_template as tpl

S = 512
DRIVER = r'''
#include <stdio.h>
#include <stdlib.h>
#include "ca74_logfs.h"
static FILE *img;
static int rd(uint32_t lba, uint32_t n, void *buf) {
    if (fseek(img, (long)lba * 512L, SEEK_SET)) return 1;
    return fread(buf, 512, n, img) == n ? 0 : 1;
}
int main(int argc, char **argv) {
    static uint8_t scratch[1024]; uint32_t lba[CA74_SECTORS];
    if (argc < 2) return 8;
    img = fopen(argv[1], "rb");
    if (!img) return 9;
    int r = ca74_locate(rd, scratch, lba);
    printf("%d", r);
    if (!r) for (unsigned i = 0; i < CA74_SECTORS; ++i) printf(" %u", lba[i]);
    printf("\n");
    return 0;
}
'''


class Image:
    def __init__(self, sectors):
        self.b = bytearray(sectors * S)

    def put(self, lba, data):
        self.b[lba * S:lba * S + len(data)] = data


def mbr(img, part, size, ptype):
    e = struct.pack('<B3sB3sII', 0, b'\x00\x02\x00', ptype, b'\xfe\xff\xff', part, size)
    img.b[446:462] = e
    img.b[510:512] = b'\x55\xaa'


def fat_image(kind, spc, files, fragment=None, deleted_first=False, lfn=True):
    """kind 16 or 32. files: [(name83, bytes)]. fragment: name whose clusters are split in two runs."""
    part, total = 2048, 70000 if kind == 16 else 600000
    rsvd = 1 if kind == 16 else 32
    nfats, rootents = 2, (512 if kind == 16 else 0)
    clusters_est = total // spc
    fatsz = ((clusters_est + 2) * (2 if kind == 16 else 4) + S - 1) // S
    img = Image(part + total)
    mbr(img, part, total, 0x06 if kind == 16 else 0x0C)
    v = bytearray(S)
    v[0:3] = b'\xeb\x58\x90'
    v[3:11] = b'MSDOS5.0'
    struct.pack_into('<HBHBHHBH', v, 11, S, spc, rsvd, nfats, rootents, 0, 0xF8, fatsz if kind == 16 else 0)
    struct.pack_into('<I', v, 32, total)
    if kind == 32:
        struct.pack_into('<IHHI', v, 36, fatsz, 0, 0, 2)
        v[82:90] = b'FAT32   '
    else:
        v[54:62] = b'FAT16   '
    v[510:512] = b'\x55\xaa'
    img.put(part, v)
    fat_lba = part + rsvd
    root_lba = fat_lba + nfats * fatsz
    root_secs = rootents * 32 // S
    data_lba = root_lba + root_secs
    clus = lambda c: data_lba + (c - 2) * spc
    width = 2 if kind == 16 else 4
    endmark = 0xFFFF if kind == 16 else 0x0FFFFFFF

    def setfat(c, val):
        for k in range(nfats):
            off = (fat_lba + k * fatsz) * S + c * width
            img.b[off:off + width] = val.to_bytes(width, 'little')

    setfat(0, 0xFFF8 if kind == 16 else 0x0FFFFFF8)
    setfat(1, endmark)
    nxt = 2
    root_entries = []
    if kind == 32:
        root_clus = nxt
        setfat(root_clus, endmark)
        nxt += 1
    where = {}
    for name, body in files:
        n = max(1, -(-len(body) // (spc * S)))
        if name == fragment:
            runs = [list(range(nxt, nxt + n // 2)), list(range(nxt + n // 2 + 3, nxt + n + 3))]
            chain = runs[0] + runs[1]
            nxt += n + 3
        else:
            chain = list(range(nxt, nxt + n))
            nxt += n
        for a, b in zip(chain, chain[1:] + [None]):
            setfat(a, endmark if b is None else b)
        for i, c in enumerate(chain):
            img.put(clus(c), body[i * spc * S:(i + 1) * spc * S])
        where[name] = [clus(c) + s for c in chain for s in range(spc)]
        e = bytearray(32)
        e[0:11] = name.encode()
        e[11] = 0x20
        struct.pack_into('<HHI', e, 20, chain[0] >> 16, 0, 0)
        struct.pack_into('<HI', e, 26, chain[0] & 0xFFFF, len(body))
        if lfn:
            l = bytearray(32)
            l[0], l[11] = 0x41, 0x0F
            root_entries.append(bytes(l))
        root_entries.append(bytes(e))
    if deleted_first:
        d = bytearray(root_entries[-1])
        d[0] = 0xE5
        root_entries.insert(0, bytes(d))
    root = b''.join(root_entries)
    if kind == 16:
        img.put(root_lba, root)
    else:
        img.put(clus(root_clus), root)
    return img, where


def exfat_image(files, nofat=True, fragment=None, root_two=False, lowercase=False, deleted=False):
    part, total, spc_shift = 2048, 400000, 3
    spc = 1 << spc_shift
    img = Image(part + total)
    mbr(img, part, total, 0x07)
    fat_off, heap_off = 128, 2048
    clusters = (total - heap_off) >> spc_shift
    v = bytearray(S)
    v[0:3] = b'\xeb\x76\x90'
    v[3:11] = b'EXFAT   '
    struct.pack_into('<QQIIIII', v, 64, part, total, fat_off, 1024, heap_off, clusters, 4)   # root at cluster 4
    v[108], v[109], v[110] = 9, spc_shift, 1
    v[510:512] = b'\x55\xaa'
    img.put(part, v)
    clus = lambda c: part + heap_off + ((c - 2) << spc_shift)

    def setfat(c, val):
        off = (part + fat_off) * S + c * 4
        img.b[off:off + 4] = struct.pack('<I', val)

    setfat(0, 0xFFFFFFF8)
    setfat(1, 0xFFFFFFFF)
    for c in (2, 3):
        setfat(c, 0xFFFFFFFF)          # bitmap, upcase
    root = [4, 5] if root_two else [4]
    for a, b in zip(root, root[1:] + [None]):
        setfat(a, 0xFFFFFFFF if b is None else b)
    nxt = 6

    def entry_set(name, first, length, flags):
        nm = name.encode('utf-16-le')
        nchars = len(name)
        names = []
        for k in range(0, nchars, 15):
            e = bytearray(32)
            e[0] = 0xC1
            chunk = nm[2 * k:2 * (k + 15)]
            e[2:2 + len(chunk)] = chunk
            names.append(bytes(e))
        f = bytearray(32)
        f[0], f[1] = 0x85, 1 + len(names)
        st = bytearray(32)
        st[0], st[1], st[3] = 0xC0, flags, nchars
        struct.pack_into('<QII Q', st, 8, length, 0, first, length) if False else None
        struct.pack_into('<Q', st, 8, length)
        struct.pack_into('<IQ', st, 20, first, length)
        return bytes(f) + bytes(st) + b''.join(names)

    sets = [bytes([0x83, 4]) + 'Z5  '.encode('utf-16-le') + bytes(22),
            bytes([0x81, 0]) + bytes(18) + struct.pack('<IQ', 2, 4096),
            bytes([0x82, 0]) + bytes(18) + struct.pack('<IQ', 3, 128)]
    where = {}
    for name, body in files:
        n = max(1, -(-len(body) // (spc * S)))
        if name == fragment:
            chain = list(range(nxt, nxt + n // 2)) + list(range(nxt + n // 2 + 2, nxt + n + 2))
            nxt += n + 2
            flags = 1
        else:
            chain = list(range(nxt, nxt + n))
            nxt += n
            flags = 3 if nofat else 1
        if flags == 1:
            for a, b in zip(chain, chain[1:] + [None]):
                setfat(a, 0xFFFFFFFF if b is None else b)
        for i, c in enumerate(chain):
            img.put(clus(c), body[i * spc * S:(i + 1) * spc * S])
        where[name] = [clus(c) + s for c in chain for s in range(spc)]
        shown = name.lower() if lowercase and name.upper() == 'SAPPLOG.BIN' else name
        if deleted and name.upper() == 'SAPPLOG.BIN':
            dead = bytearray(entry_set(shown, 0x7000, len(body), flags))
            for k in range(0, len(dead), 32):
                dead[k] &= 0x7F
            sets.append(bytes(dead))
        sets.append(entry_set(shown, chain[0], len(body), flags))
    root_bytes = b''.join(sets)
    csize = spc * S
    if root_two:                                   # pad so the last sets land in the second root cluster
        pad = csize - len(b''.join(sets[:-1]))
        filler = bytes([0x85 & 0x7F, 1]) + bytes(30) + bytes([0xC0 & 0x7F]) + bytes(31)
        root_bytes = b''.join(sets[:-1]) + (filler * (pad // 64 + 1))[:pad] + sets[-1]
    for i, c in enumerate(root):
        img.put(clus(c), root_bytes[i * csize:(i + 1) * csize])
    return img, where


def run(cbin, img):
    with tempfile.NamedTemporaryFile(delete=False) as f:
        f.write(img.b)
    try:
        out = subprocess.run([cbin, f.name], capture_output=True, text=True, check=True).stdout.split()
    finally:
        os.unlink(f.name)
    return int(out[0]), [int(x) for x in out[1:]]


def main():
    tmp = Path(tempfile.mkdtemp())
    (tmp / 'drv.c').write_text(DRIVER)
    cbin = tmp / 'drv'
    subprocess.run(['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-DCA74_LOG', '-I', str(HERE), str(tmp / 'drv.c'),
                    str(HERE / 'ca74_logfs.c'), '-o', str(cbin)], check=True)
    log = tpl.make(0x12AB34)
    other = bytes(range(256)) * 300
    bad = bytearray(log)
    bad[37 * 512 + 9] = ord('0') if bad[37 * 512 + 9] != ord('0') else ord('1')
    cases = []
    for kind, spc in ((16, 4), (32, 64), (32, 8)):
        img, w = fat_image(kind, spc, [('Z5MAIN  BIN', other), ('SAPP    BIN', other[:5000]), ('SAPPLOG BIN', log)])
        cases.append((f'FAT{kind} spc{spc}', img, 0, w['SAPPLOG BIN'][:64]))
    img, w = fat_image(32, 8, [('Z5MAIN  BIN', other), ('SAPPLOG BIN', log)], fragment='SAPPLOG BIN', deleted_first=True)
    cases.append(('FAT32 fragmented + deleted twin', img, 0, w['SAPPLOG BIN'][:64]))
    img, w = fat_image(16, 4, [('SAPPLOG BIN', bytes(bad))])
    cases.append(('FAT16 marker changed in sector 37', img, 6, None))
    img, w = fat_image(16, 4, [('SAPPLOG BIN', log[:16384])])
    cases.append(('FAT16 wrong size', img, 4, None))
    img, w = fat_image(16, 4, [('Z5MAIN  BIN', other)])
    cases.append(('FAT16 no log file', img, 3, None))
    ex = [('Z5MAIN.BIN', other), ('SAPP.BIN', other[:5000]), ('SAPPLOG.BIN', log)]
    img, w = exfat_image(ex)
    cases.append(('exFAT contiguous', img, 0, w['SAPPLOG.BIN'][:64]))
    img, w = exfat_image(ex, fragment='SAPPLOG.BIN', deleted=True, lowercase=True)
    cases.append(('exFAT FAT chain, lower-case name, deleted twin', img, 0, w['SAPPLOG.BIN'][:64]))
    img, w = exfat_image(ex, root_two=True)
    cases.append(('exFAT root directory over two clusters', img, 0, w['SAPPLOG.BIN'][:64]))
    img, w = exfat_image([('Z5MAIN.BIN', other), ('SAPPLOG.BIN', bytes(bad))])
    cases.append(('exFAT marker changed', img, 6, None))
    blank = Image(4096)
    cases.append(('blank card', blank, 2, None))
    failed = 0
    for name, img, want, lbas in cases:
        r, got = run(cbin, img)
        ok = r == want and (lbas is None or got == lbas)
        failed += not ok
        print(f'[{"PASS" if ok else "FAIL"}] {name}: result {r}' + ('' if ok or lbas is None else f' lbas {got[:4]} vs {lbas[:4]}'))
    assert tpl.check(log) == 0x12AB34 and 'empty' in tpl.text(log)
    if failed:
        raise SystemExit(f'{failed} case(s) failed')
    print('all', len(cases), 'cases passed')


if __name__ == '__main__':
    main()
