/* g9_night.h -- feature 3: Night Mode (G9 "Night Mode": LCD / LVF rendered in red), GX80 v1.2 port.
 * Findings: tmp/nightG9F/sections/feature3.md.
 *
 * Mechanism (GX80 v1.2): the LCDIF output stage of the display controller (MMIO 0x7c056400..) has three per-channel
 * 16-segment tone LUTs (R 0x7c05646c, G 0x7c056498, B 0x7c0564c4: {enable, 2 width words, 8 increment words}) that
 * sit after the plane mixer, so they recolour live view AND OSD. The firmware keeps a per-output (LCD/EVF) copy of
 * these 33 registers in RAM (0x1d75f44, 2 interleaved variants, "avio_lcdevf_venus_MTX") and commits the variant of
 * the active output on the next frame whenever its state word 0x1d75f3c is 0 (LCD) or 1 (EVF) -- which the firmware
 * itself sets on every LCD/EVF switch (0x2d3634 from 0x2e6d6e). Night mode = write red-only curves into that RAM table
 * and request a commit; removing = restore the table (identity, disabled) and request a commit.
 */
#pragma once
#include "plat.h"

typedef struct {
    u8 lcd_on;      /* 0 off, 1 on: rear monitor in red                                       */
    u8 lcd_level;   /* 1..5: red brightness 20/40/60/80/100 % (5 = red channel unchanged)      */
    u8 evf_on;      /* 0 off, 1 on: viewfinder in red                                          */
    u8 evf_level;   /* 1..5 as lcd_level                                                       */
    u8 luma;        /* 0 = red channel only (blue/green content goes dark);
                       1 = luminance -> red (default): chroma gain 0x7c056418[15:0] := 0 while the active output is
                           in night mode, so the red curve sees Y (G9 does luma -> red with its own matrix)        */
} g9_night_cfg;

#define G9_NIGHT_LEVEL_MIN 1
#define G9_NIGHT_LEVEL_MAX 5
#define G9_NIGHT_CFG_DEFAULT { 1, 3, 1, 3, 1 }

int  g9_night_init(void);                       /* verify firmware code/data; 0 ok, G9P_ERR_VERSION (-1) refused   */
int  g9_night_apply(const g9_night_cfg *c);     /* store cfg, write table, request commit; refuses foreign table changes; 0 ok, <0 refused */
void g9_night_remove(void);                     /* restore only words still holding our values and commit; idempotent */
void g9_night_poll(void);                       /* NOVA task, ~2..10 Hz: re-request a commit if the hardware lost it */
int  g9_night_toggle(void);                     /* Fn G9FN_NIGHT_MODE: returns 1 = now on, 0 = now off, <0 error    */
int  g9_night_active(void);                     /* 1 when red curves are installed                                 */
