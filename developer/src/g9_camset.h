/* g9_camset.h -- feature 4: Save / Restore Camera Setting (G9 Setup item 0xf5) for the GX80 v1.2 (pass nightG9F-SET).
 * Findings: tmp/nightG9F/sections/feature4.md.
 *
 * What is saved: exactly the bytes the firmware's own custom-set copier 0xc2978 moves (the "custom-set block"):
 *   current block  U 0x40010..0x401fd (0x1ee), 0x41c00..0x41c03, 0x42600..0x42647 (style adjust rows),
 *                  0x44000..0x4403f and 0x44200..0x4423f (per-style WB rows)
 *   C slots 0..5   0x40e10/0x41010/0x41210/0x41610/0x42010/0x42210 (+0x1ed), byte 0x42e00+0x100k, 0x41c04+4k (4),
 *                  style rows 0x42648+0x48k, WB rows 0x44040+0x40k, (k<4) 0x44240+0x40k
 * Never saved / never written: U header + validity signature words, setup/global area 0x401fe..0x40e0f (language,
 * region gate 0x4025b, power-up state words 0x40410..0x4042a incl. area code 0x40428 / initial-settings 0x40426 /
 * generation token 0x40416), 0x41e00 block, power-off counter 0x41fe4, flash slot image 0x44800.., F area 0x49000..
 * (calibration / EEPROM image), bank 3 0x55000.. (logs, network), clock.
 *
 * Restore = the tail of the firmware's own "Utilize Custom Set" routine 0xbe56e (minus its slot copy): write the
 * current block into U, then 0x364860() (U -> mirror reload + mode descriptor + mode load), then, when 0x2b04c8() == 1,
 * 0x2b20b8() (full mode re-initialisation 0x2b1fb8(mode, 3)). Runs as one job in the UI task (p_ui_call).
 * No flash write is made; the camera persists U at the next power-off as for any menu change.
 */
#pragma once
#include "plat.h"

#define G9CS_FILES        10            /* a:\NOVACS01.BIN .. a:\NOVACS10.BIN */
#define G9CS_MAGIC        0x3153434eu   /* "NCS1" */
#define G9CS_HDR_VERSION  1u
#define G9CS_MODEL        0x30385847u   /* "GX80" */
#if defined(NOVA_FW) && NOVA_FW == 13
#define G9CS_FWVER        0x00010300u   /* v1.3 (port13): files are refused across firmware versions */
#else
#define G9CS_FWVER        0x00010200u   /* v1.2 */
#endif
#define G9CS_LAYOUT       1u            /* region table below, version 1 */
#define G9CS_CUR_LEN      0x2bau        /* current block bytes (0x1ee+4+0x48+0x40+0x40) */
#define G9CS_MAX_FILE     6144u         /* with slots: 64 + 0x2ba + 4060 = 4822 */

/* restore errors (beyond G9P_ERR_*) */
#define G9CS_E_MAGIC   (-10)
#define G9CS_E_MODEL   (-11)            /* model / firmware version / layout / fingerprint mismatch */
#define G9CS_E_LEN     (-12)
#define G9CS_E_CRC     (-13)
#define G9CS_E_RANGE   (-14)            /* a field outside its value range: index in g9cs_last_detail() */
#define G9CS_E_CUSTOM  (-15)            /* camera is in a C (custom) mode: restore would be undone when leaving it */
#define G9CS_E_SIG     (-16)            /* U validity check failed after the write: rolled back */

typedef struct {
    u8 slot;          /* 1..10: file number used by Save / Load / Delete                                 [1..10]      */
    u8 with_slots;    /* 0 = current settings only, 1 = also save/restore the six C slots                 [OFF, ON]    */
    u8 keep_on_format;/* G9 "Keep Settings While Format": not implemented on the GX80 (NOVA files live on the card;
                         a camera Format erases them) -- always 0, shown greyed                               [OFF]        */
    u8 pad;
} g9cs_cfg;

/* file header (64 bytes, little endian, all u32) */
typedef struct {
    u32 magic, hdr_version, model, fwver, layout;
    u32 payload_len;         /* bytes after the header */
    u32 payload_crc;         /* CRC-32 (IEEE) of the payload */
    u32 fp_copier;           /* CRC-32 of the firmware custom-set copier code 0xc2978..0xc2bd1 (layout fingerprint) */
    u32 fp_reload;           /* CRC-32 of 0x364860..0x3648c7 + 0xbe56e..0xbe59d (apply path fingerprint) */
    u32 fp_image;            /* CRC-32 of program 0x20000..0x203ff (model + firmware identity) */
    u32 flags;               /* bit 0 current block, bit 1 C slots */
    u32 power_off_count;     /* informational: [0x41fe4] at save time (never restored) */
    u32 reserved[3];
    u32 hdr_crc;             /* CRC-32 of the 60 bytes before */
} g9cs_hdr;

int  g9cs_init(void);                      /* verify v1.2 code + data signatures; 0 = usable */
int  g9cs_apply(const g9cs_cfg *c);        /* stores the cfg (no patches; nothing to install) */
void g9cs_remove(void);                    /* nothing patched: no-op */
int  g9cs_save(int slot, int with_slots);  /* build + write a:\NOVACSnn.BIN; bytes written or <0 */
int  g9cs_check(int slot);                 /* read + full validation, no change; 0 = restorable */
int  g9cs_restore(int slot, int with_slots); /* validate, then apply in the UI task; 0 = done */
int  g9cs_delete(int slot);                /* overwrite the file with an invalid header (no delete in plat.h) */
int  g9cs_last_detail(void);               /* extra info for the last error (range-table row, ...) */

/* building blocks (exported for the emulator test) */
int  g9cs_build(u8 *buf, u32 max, int with_slots);   /* file image from live RAM; length or <0 */
int  g9cs_validate(const u8 *buf, u32 len);          /* 0 or G9CS_E_* */
int g9cs_commit_job(u32 buf, u32 len, u32 with_slots, u32 unused); /* UI-task job: write + reload; 0 or <0 */
int g9cs_scratch_busy(void);             /* 1 while the UI restore job uses nova_scratch as its undo buffer */
