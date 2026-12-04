/* Ca74: find the sectors of A:\SAPPLOG.BIN by parsing the card's file system read-only (MBR, then FAT16, FAT32 or
 * exFAT root directory), and check that every sector still carries the template marker before anything is written.
 * The boot loader's file write is a stub (0x1000B85A returns 0x80002010), so SAPP writes raw sectors with the SD
 * driver; this file decides which sectors, and refuses unless all 64 are the template's own.
 * Pure C with a sector-read callback, so it is also compiled for the host test (test_ca74_logfs.py).
 * camera_verified: false. */
#ifdef CA74_LOG   /* empty unless built as Ca74 (other builds share the source list) */
#include <stdint.h>
#include "ca74_logfs.h"

#define RD16(p, o) ((uint32_t)(p)[(o)] | (uint32_t)(p)[(o) + 1] << 8)
#define RD32(p, o) (RD16(p, o) | RD16(p, (o) + 2) << 16)

typedef struct {
    ca74_read_fn rd;
    uint8_t *buf;           /* 512-byte scratch */
    uint32_t part, kind;    /* kind 1 FAT16, 2 FAT32, 3 exFAT */
    uint32_t fat_lba, data_lba, spc_shift, root_lba, root_secs, root_clus, clusters;
    uint32_t fat_cached;    /* FAT sector currently in fat_buf + 1 (0 none) */
    uint8_t *fat_buf;       /* second 512-byte scratch */
} fsctx;

static int rd1(fsctx *f, uint32_t lba, uint8_t *buf) { return f->rd(lba, 1u, buf); }

static uint32_t clus_lba(const fsctx *f, uint32_t c) { return f->data_lba + ((c - 2u) << f->spc_shift); }

/* next cluster in the FAT (FAT16 2-byte, FAT32/exFAT 4-byte entries); 0 on error, 0xFFFFFFFF at the end */
static uint32_t fat_next(fsctx *f, uint32_t c)
{
    uint32_t shift = f->kind == 1u ? 1u : 2u, off = c << shift, sec = f->fat_lba + (off >> 9);
    if (c < 2u || c >= f->clusters + 2u) return 0u;
    if (f->fat_cached != sec + 1u) {
        if (rd1(f, sec, f->fat_buf)) return 0u;
        f->fat_cached = sec + 1u;
    }
    off &= 511u;
    if (f->kind == 1u) {
        uint32_t v = RD16(f->fat_buf, off);
        return v >= 0xFFF8u ? 0xFFFFFFFFu : v;
    }
    uint32_t v = RD32(f->fat_buf, off);
    if (f->kind == 2u) v &= 0x0FFFFFFFu;
    if ((f->kind == 2u && v >= 0x0FFFFFF8u) || (f->kind == 3u && v >= 0xFFFFFFF8u)) return 0xFFFFFFFFu;
    return v;
}

static int is_vbr(const uint8_t *s, uint32_t *kind)
{
    if (s[510] != 0x55u || s[511] != 0xAAu) return 0;
    if (s[3] == 'E' && s[4] == 'X' && s[5] == 'F' && s[6] == 'A' && s[7] == 'T') { *kind = 3u; return 1; }
    if ((s[0] == 0xEBu || s[0] == 0xE9u) && RD16(s, 11) == 512u && s[13] && !(s[13] & (s[13] - 1u)) && s[16]) {
        *kind = 0u;    /* FAT, size decided by the cluster count */
        return 1;
    }
    return 0;
}

static uint32_t log2u(uint32_t v) { uint32_t n = 0; while (v > 1u) { v >>= 1; n++; } return n; }

static int mount(fsctx *f)
{
    uint8_t *s = f->buf;
    uint32_t kind = 0;
    if (rd1(f, 0u, s)) return CA74_E_READ;
    f->part = 0u;
    if (!is_vbr(s, &kind)) {
        if (s[510] != 0x55u || s[511] != 0xAAu) return CA74_E_NOFS;
        for (uint32_t i = 0; i < 4u && !f->part; ++i)
            if (s[446 + 16 * i + 4] && s[446 + 16 * i + 4] != 0xEEu) f->part = RD32(s, 446 + 16 * i + 8);
        if (!f->part || rd1(f, f->part, s) || !is_vbr(s, &kind)) return CA74_E_NOFS;
    }
    if (kind == 3u) {
        if (s[108] != 9u || s[109] > 15u) return CA74_E_NOFS;
        f->kind = 3u;
        f->fat_lba = f->part + RD32(s, 80);
        f->data_lba = f->part + RD32(s, 88);
        f->clusters = RD32(s, 92);
        f->root_clus = RD32(s, 96);
        f->spc_shift = s[109];
        return 0;
    }
    uint32_t spc = s[13], rsvd = RD16(s, 14), nfats = s[16], rootents = RD16(s, 17);
    uint32_t fatsz = RD16(s, 22) ? RD16(s, 22) : RD32(s, 36);
    uint32_t total = RD16(s, 19) ? RD16(s, 19) : RD32(s, 32);
    if (rootents & 15u) return CA74_E_NOFS;
    f->spc_shift = log2u(spc);
    f->fat_lba = f->part + rsvd;
    f->root_lba = f->fat_lba + nfats * fatsz;
    f->root_secs = rootents >> 4;
    f->data_lba = f->root_lba + f->root_secs;
    uint32_t used = f->data_lba - f->part;
    if (!fatsz || total <= used) return CA74_E_NOFS;
    f->clusters = (total - used) >> f->spc_shift;
    if (f->clusters < 4085u) return CA74_E_NOFS;                 /* FAT12: not supported */
    f->kind = RD16(s, 22) ? 1u : 2u;                             /* FAT32 BPB: 16-bit FAT size 0, root in a cluster */
    if (f->kind == 2u && rootents) return CA74_E_NOFS;
    f->root_clus = f->kind == 2u ? RD32(s, 44) : 0u;
    return 0;
}

/* entry stream state for the root-directory scan */
typedef struct {
    uint32_t found, first, size_lo, size_hi, nofat;
    uint32_t want, have_stream, namelen, nameok, pos;   /* exFAT entry set in progress */
} scan;

static const char target83[11] = {'S', 'A', 'P', 'P', 'L', 'O', 'G', ' ', 'B', 'I', 'N'};
static const char target_long[11] = {'S', 'A', 'P', 'P', 'L', 'O', 'G', '.', 'B', 'I', 'N'};

static uint32_t up(uint32_t c) { return c >= 'a' && c <= 'z' ? c - 32u : c; }

/* returns 1 to stop (end of directory or found) */
static int entry(fsctx *f, scan *sc, const uint8_t *e)
{
    if (f->kind != 3u) {
        if (!e[0]) return 1;
        if (e[0] == 0xE5u || e[11] == 0x0Fu || (e[11] & 0x18u)) return 0;
        for (uint32_t i = 0; i < 11u; ++i) if (e[i] != (uint8_t)target83[i]) return 0;
        sc->found = 1u;
        sc->first = RD16(e, 26) | (f->kind == 2u ? RD16(e, 20) << 16 : 0u);
        sc->size_lo = RD32(e, 28);
        sc->nofat = 0u;
        return 1;
    }
    uint32_t type = e[0];
    if (!type) return 1;
    if (type == 0x85u) {                       /* file: start a new entry set */
        sc->want = e[1]; sc->have_stream = 0u; sc->nameok = 1u; sc->pos = 0u;
        return 0;
    }
    if (!sc->want) return 0;
    if (!(type & 0x80u)) { sc->want = 0u; return 0; }   /* unexpected: drop the set */
    sc->want--;
    if (type == 0xC0u) {
        sc->have_stream = 1u;
        sc->nofat = (e[1] & 2u) ? 1u : 0u;
        sc->namelen = e[3];
        sc->first = RD32(e, 20);
        sc->size_lo = RD32(e, 24); sc->size_hi = RD32(e, 28);
        if (sc->namelen != 11u) sc->nameok = 0u;
    } else if (type == 0xC1u && sc->have_stream) {
        for (uint32_t i = 0; i < 15u && sc->pos < sc->namelen; ++i, ++sc->pos) {
            uint32_t ch = RD16(e, 2 + 2 * i);
            if (sc->pos >= 11u || up(ch) != (uint32_t)target_long[sc->pos]) sc->nameok = 0u;
        }
    }
    if (!sc->want && sc->have_stream && sc->nameok && sc->pos == 11u) { sc->found = 1u; return 1; }
    return 0;
}

static int scan_root(fsctx *f, scan *sc)
{
    if (f->kind == 1u) {
        for (uint32_t s = 0; s < f->root_secs; ++s) {
            if (rd1(f, f->root_lba + s, f->buf)) return CA74_E_READ;
            for (uint32_t i = 0; i < 512u; i += 32u) if (entry(f, sc, f->buf + i)) return 0;
        }
        return 0;
    }
    uint32_t c = f->root_clus;
    for (uint32_t n = 0; n < 64u; ++n) {               /* root directory: at most 64 clusters */
        if (c < 2u || c >= f->clusters + 2u) return CA74_E_CHAIN;
        for (uint32_t s = 0; s < (1u << f->spc_shift); ++s) {
            if (rd1(f, clus_lba(f, c) + s, f->buf)) return CA74_E_READ;
            for (uint32_t i = 0; i < 512u; i += 32u) if (entry(f, sc, f->buf + i)) return 0;
        }
        c = fat_next(f, c);
        if (c == 0xFFFFFFFFu) return 0;
        if (!c) return CA74_E_CHAIN;
    }
    return 0;
}

static uint32_t hexv(uint32_t ch)
{
    if (ch >= '0' && ch <= '9') return ch - '0';
    if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10u;
    return 0xFFu;
}

/* "#Z5LOG" + 2 hex index + 6 hex nonce + "\r\n" */
int ca74_marker_ok(const uint8_t *s, uint32_t index, uint32_t *nonce)
{
    static const char m[6] = {'#', 'Z', '5', 'L', 'O', 'G'};
    for (uint32_t i = 0; i < 6u; ++i) if (s[i] != (uint8_t)m[i]) return 0;
    uint32_t v = 0;
    for (uint32_t i = 6; i < 14u; ++i) {
        uint32_t d = hexv(s[i]);
        if (d > 15u) return 0;
        v = v << 4 | d;
    }
    if (s[14] != '\r' || s[15] != '\n' || (v >> 24) != index) return 0;
    if (index == 0u) *nonce = v & 0xFFFFFFu;
    return (v & 0xFFFFFFu) == *nonce;
}

int ca74_locate(ca74_read_fn rd, uint8_t *scratch, uint32_t *lba_out)
{
    fsctx f;
    scan sc;
    uint8_t *p = (uint8_t *)&sc;
    for (uint32_t i = 0; i < sizeof sc; ++i) p[i] = 0;
    f.rd = rd; f.buf = scratch; f.fat_buf = scratch + 512; f.fat_cached = 0u;
    int r = mount(&f);
    if (r) return r;
    r = scan_root(&f, &sc);
    if (r) return r;
    if (!sc.found) return CA74_E_NOFILE;
    if (sc.size_lo != CA74_SECTORS * 512u || sc.size_hi) return CA74_E_SIZE;
    uint32_t c = sc.first, k = 0, per = 1u << f.spc_shift;
    while (k < CA74_SECTORS) {
        if (c < 2u || c >= f.clusters + 2u) return CA74_E_CHAIN;
        for (uint32_t s = 0; s < per && k < CA74_SECTORS; ++s) lba_out[k++] = clus_lba(&f, c) + s;
        if (k == CA74_SECTORS) break;
        if (sc.nofat) c++;
        else {
            c = fat_next(&f, c);
            if (!c || c == 0xFFFFFFFFu) return CA74_E_CHAIN;
        }
    }
    /* every sector must be the template's own: same nonce, its own index */
    uint32_t nonce = 0;
    for (uint32_t i = 0; i < CA74_SECTORS; ++i) {
        if (rd1(&f, lba_out[i], f.buf)) return CA74_E_READ;
        if (!ca74_marker_ok(f.buf, i, &nonce)) return CA74_E_MARKER;
    }
    return 0;
}
#endif
