/* g9_afscope.h -- feature 5: G9 "AF-Point Scope" on the GX80 v1.2 (pass nightG9F-FN).  Findings: sections/feature5.md.
 *
 * Mechanism: the firmware's own MF-Assist enlargement (program 0x21795e = open, 0x292cb2 = close, state struct
 * 0x01d78c68), driven from a NOVA Fn function.  The enlarged area is the stored MF-assist position S+0x1b0/+0x1b2, which
 * the firmware keeps equal to the AF area position (AF-area screen writer 0x28cb1e writes both).
 *
 * Context: g9_afscope_press/release run in the camera's UI task (the Fn hook handler runs there; from any other task
 * queue them with p_ui_call).  g9_afscope_init/apply/remove: any task.
 *
 * Constraints (firmware gate 0x292b1c / 0x21795e, emulated): effective focus mode MF ([0x1f607e5]==3), or AFS with
 * AF+MF ON (U 0x40088 bit 7) while AF is locked ([0x1d79058]==2, half press held / AF-ON); never AFF/AFC, Digital Zoom
 * on (S+0x153), movie / 4K-photo recording (0x294b0e(0)), level-gauge / busy apps.  force_afs=1 bypasses the gate in AFS
 * only (calls the bare primitive 0x292b34; GUESS-level, opt-in).
 */
#pragma once
#include "plat.h"

typedef struct {
    u8 enable;      /* 0 off, 1 on                                                                                    */
    u8 mag;         /* 0 = camera's MF-assist magnification (U 0x400cc), 1 = 3x, 2 = 6x, 3 = 10x (G9 options)          */
    u8 hold;        /* 0 = toggle (press opens, next press closes), 1 = hold (open while the Fn button is held)       */
    u8 display;     /* 0 = camera setting "MF Assist Display" (U 0x40092 bit 0), 1 = FULL, 2 = PIP (G9 "PIP" option) */
    u8 force_afs;   /* 0 = firmware rules (default), 1 = also open in AFS without AF+MF / AF lock (GUESS, test first)  */
} g9_afscope_cfg;

int  g9_afscope_init(void);                         /* 0 = v1.2 code signatures match, G9P_ERR_VERSION otherwise       */
int  g9_afscope_apply(const g9_afscope_cfg *c);     /* store settings (no patch is installed by this feature)          */
int  g9_afscope_remove(void);                       /* close the view if we opened it (queued to the UI task), restore magnification; 0 cleared, <0 queue failed and state kept for retry */
int  g9_afscope_press(void);                        /* UI task. 1 = opened, 0 = closed (toggle), <0 refused (G9P_ERR_*) */
int  g9_afscope_release(void);                      /* UI task. hold mode: closes the view we opened. 0 = nothing to do */
int  g9_afscope_active(void);                       /* 1 = the view NOVA opened is still open (firmware state 0x1d78c68+3 != 0) */
