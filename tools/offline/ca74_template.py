"""SAPPLOG.BIN: the 32 KiB log file Ca74 writes into (made on a computer, copied to the card root).

Each of the 64 sectors starts with a 16-byte ASCII marker "#Z5LOG" + 2 hex digits (sector index) + 6 hex digits (file
nonce) + CRLF; the other 496 bytes are text (spaces in the template). SAPP only writes a sector whose marker matches
its index and the nonce of sector 0, and keeps the marker, so the file stays a template it can reuse and opens as
plain text.

    python -B tools/offline/ca74_template.py make  <new SAPPLOG.BIN>
    python -B tools/offline/ca74_template.py show  <SAPPLOG.BIN copied back from the card>
"""
import os
import sys
from pathlib import Path

SECTORS, SECTOR, MARK = 64, 512, 16
EMPTY_LINE = b'(empty: SAPP has not written this log yet)'


def make(nonce=None):
    nonce = int.from_bytes(os.urandom(3), 'big') if nonce is None else nonce & 0xFFFFFF
    out = bytearray()
    for i in range(SECTORS):
        s = bytearray(b' ' * SECTOR)
        s[:MARK] = f'#Z5LOG{i:02X}{nonce:06X}\r\n'.encode()
        if i == 0:
            s[MARK:MARK + len(EMPTY_LINE)] = EMPTY_LINE
        s[-2:] = b'\r\n'
        out += s
    return bytes(out)


def check(data):
    """returns the nonce, or raises ValueError"""
    if len(data) != SECTORS * SECTOR:
        raise ValueError(f'size {len(data)}, expected {SECTORS * SECTOR}')
    nonce = None
    for i in range(SECTORS):
        m = data[i * SECTOR:i * SECTOR + MARK]
        if m[:6] != b'#Z5LOG' or m[14:] != b'\r\n' or int(m[6:8], 16) != i:
            raise ValueError(f'sector {i}: bad marker {m!r}')
        n = int(m[8:14], 16)
        nonce = n if nonce is None else nonce
        if n != nonce:
            raise ValueError(f'sector {i}: nonce {n:06X} != {nonce:06X}')
    return nonce


def text(data):
    check(data)
    body = b''.join(data[i * SECTOR + MARK:(i + 1) * SECTOR] for i in range(SECTORS))
    lines = [ln.rstrip() for ln in body.decode('ascii', 'replace').split('\r\n')]
    return '\n'.join(ln for ln in lines if ln) + '\n'


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ('make', 'show'):
        raise SystemExit(__doc__)
    p = Path(sys.argv[2])
    if sys.argv[1] == 'make':
        if p.exists():
            raise SystemExit(f'{p} exists; not overwritten')
        p.write_bytes(make())
        print(f'wrote {p} ({SECTORS * SECTOR} bytes, nonce {check(p.read_bytes()):06X})')
    else:
        sys.stdout.write(text(p.read_bytes()))


if __name__ == '__main__':
    main()
