#ifndef CA74_LOGFS_H
#define CA74_LOGFS_H
#include <stdint.h>

#define CA74_SECTORS 64u        /* SAPPLOG.BIN = 64 sectors = 32 KiB */

enum {
    CA74_E_READ = 1,    /* a sector read failed */
    CA74_E_NOFS,        /* no MBR / FAT16 / FAT32 / exFAT volume found */
    CA74_E_NOFILE,      /* SAPPLOG.BIN not in the root directory */
    CA74_E_SIZE,        /* SAPPLOG.BIN is not exactly 32 KiB */
    CA74_E_CHAIN,       /* cluster chain outside the volume */
    CA74_E_MARKER,      /* a sector does not carry the template marker: nothing is written */
};

typedef int (*ca74_read_fn)(uint32_t lba, uint32_t count, void *buf);   /* 0 = ok */

int ca74_marker_ok(const uint8_t *sector, uint32_t index, uint32_t *nonce);
int ca74_locate(ca74_read_fn rd, uint8_t *scratch1024, uint32_t *lba_out);
#endif
