/* pstyle: Photo Style refresh, style -> tone row / colour family mapping, exact restore, and the names of
 * Cinelike D / V (V-Log L) in the native UI.  GX80 firmware v1.2 only (every patch checks original bytes).
 * Pass dayPSTYLE, 19 Nov 2026; evidence in map/photo-style-apply.md. */
#pragma once
#include "plat.h"

/* ---- firmware addresses (v1.2) ---- */
#define PS_DESC_TABLE   0x599e1cu   /* 0x2d rows x 0x18 {index, A, B, C, D, ev-word} */
#define PS_DESC_ROWS    0x2d
#define PS_FAMILY_TABLE 0x59a254u   /* 9 records x 0x13e */
#define PS_FAMILY_SIZE  0x13e
#define PS_FAMILIES     9
#define PS_UI_STATE     0x01f5d0c8u /* +0x384 photo style (UI value 0..10), +0x38c base style (Custom resolved) */
#define PS_SETTINGS     0x020709b8u /* engine copy: +0x22 style, +0x29 base style, +0x17 ISO index, +0x6b filter */
#define PS_HOLDER       0x0206ed64u /* live parameter holder: +4 row index in use, +0x1f0 family in use */
#define PS_REQUEST      0x0206fc5cu /* per-frame recompute request word (consumed by the AE/param task every frame) */

/* ---- A. refresh ---- */
int  pstyle_refresh(void);          /* ask the firmware to recompute the current style (next live frame). 0 = queued */
int  pstyle_refresh_pending(void);  /* 1 while the request word has not been consumed (no live view = stays pending) */

/* ---- current style ---- */
int  pstyle_current(void);          /* UI photo style 0..10 (7 = Custom) */
int  pstyle_base(void);             /* style the engine renders (Custom resolved to its base) */
int  pstyle_iso_variant(void);      /* 0 normal, 1/2/3 = extended low ISO (ISO index 7/6/5): selects rows 9..0x17 */
int  pstyle_live_row(void);         /* descriptor row the live holder uses now (authoritative after a recompute) */
int  pstyle_live_family(void);      /* colour family the live holder uses now */

/* ---- mapping (P/A/S/M/Creative Video, no filter effect, no scene mode) ---- */
int  pstyle_row_for(int base_style, int iso_variant);   /* -1 if out of range */
int  pstyle_family_for(int base_style);
int  pstyle_rows_of_style(int base_style, int *rows, int max);  /* every row a style can use (all ISO variants) */
void pstyle_row_ptrs(int row, u32 out[4]);             /* effective A,B,C,D records after the firmware's fill rules */

/* ---- tone records: install with pointer change (defeats the 0x248e5e cache), exact restore from ROM ---- */
#define PS_A 1
#define PS_B 2
#define PS_C 4
#define PS_D 8
int  pstyle_install_curve(int row, const u8 rec[42], int which);  /* which = PS_A|..; 0 ok, <0 error */
int  pstyle_install_curve_ptr(int row, const u8 rec[42], int which); /* tracked pointer to a caller-owned stable record */
void pstyle_restore_row(int row);                                /* ROM pointers for this row */
void pstyle_restore_all_rows(void);
int  pstyle_row_is_rom(int row);
/* families: exact restore from the ROM image compiled in (not from a RAM snapshot). set8/set16 edit only the
 * tone-gain/mixer range 0x10..0xbf and reject other offsets; copy_rom replaces the whole record. */
void pstyle_family_set8(int f, u32 off, u8 v);
void pstyle_family_set16(int f, u32 off, u16 v);
void pstyle_family_copy_rom(int f, int src_f);
void pstyle_restore_family(int f);
void pstyle_restore_all_families(void);
int  pstyle_family_is_rom(int f);
const u8 *pstyle_rom_family(int f);
u32  pstyle_rom_desc_word(int row, int k);                       /* k 0..5 */

/* ---- B. names / icons of styles 8, 9 (10) ---- */
int  pstyle_names_enable(int on);   /* 1 = on, 0 = off; <0 = original bytes not found (not v1.2 / patched by others) */
int  pstyle_names_active(void);
