/* g9_afscope.c -- feature 5: AF-Point Scope via the firmware's MF-Assist enlargement (GX80 v1.2).  See g9_afscope.h. */
#include "g9ports.h"

#define FW_MFA_OPEN    0x21795eu   /* (mode 1 frame / 2 FULL / 3 PIP, cause 1 button / 2 ring / 3,4 positioned, x, y, flag) -> 1 opened */
#define FW_MFA_CLOSE   0x292cb2u   /* () close + LV zoom off (0x2377dc mode 0) */
#define FW_MFA_STATE   0x292bdcu   /* () -> 0 closed, 1 frame, 2 enlarged */
#define FW_MFA_RAW     0x292b34u   /* (mode, x, y, flag) bare open, no gate */
#define FW_MFA_MODESEL 0x292e6eu   /* (1) -> 2 FULL / 3 PIP from "MF Assist Display" */
#define FW_MFA_MAG     0x28cb02u   /* (mag x100) -> U 0x400cc + S+0x1b4 */
#define FW_ZOOMSTATE   0x29411eu
#define FW_DZOOM       0x29456cu   /* Digital Zoom on (S+0x153) */
#define FW_RECORDING   0x294b0eu   /* (0) movie or 4K-photo/Post-Focus recording */
#define MFA_ST         0x01d78c68u /* +0 last mode, +1 sub, +2 cause, +3 mode now (0/1/2/3), +4 prev mode */
#define S_BASE         0x01f600c8u
#define S_MFA_X        (S_BASE + 0x1b0u)
#define S_MFA_Y        (S_BASE + 0x1b2u)
#define S_MFA_MAG      (S_BASE + 0x1b4u)
#define S_DZOOM        (S_BASE + 0x153u)
#define FOCUS_EFF      0x01f607e5u /* 3 MF, 4 AFS, 5 AFC, 6 AFF */

static const u32 SIG[][2] = {
    { FW_MFA_OPEN, 0x4ff8e92du }, { FW_MFA_CLOSE, 0x2400b5f8u }, { FW_MFA_STATE, 0x200049aeu }, { FW_MFA_RAW, 0x4dd8b5f8u },
    { FW_MFA_MODESEL, 0xf04f0001u }, { FW_MFA_MAG, 0xb5104999u }, { FW_ZOOMSTATE, 0x200049a9u }, { FW_DZOOM, 0x20004940u },
    { FW_RECORDING, 0x28012200u } };

static g9_afscope_cfg cfg;
static int ok_fw = 0;
static volatile int opened;          /* NOVA opened the view and has not closed it */
static int mag_saved = -1;           /* magnification before we changed it (U 0x400cc / S+0x1b4), -1 = untouched */

static u32 call5(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3, u32 a4)
{
    u32 (*f)(u32, u32, u32, u32, u32) = (u32 (*)(u32, u32, u32, u32, u32))(fn | 1u);
    return f(a0, a1, a2, a3, a4);
}
static u32 fw(u32 fn, u32 a0) { return p_call(fn | 1u, a0, 0, 0, 0); }

int g9_afscope_init(void)
{
    ok_fw = 0;
    for (u32 i = 0; i < sizeof SIG / sizeof SIG[0]; i++) {
        u32 a = SIG[i][0];
        u32 w = (u32)p_peek16(a) | ((u32)p_peek16(a + 2) << 16);    /* code is only 2-byte aligned */
        if (w != SIG[i][1]) return G9P_ERR_VERSION;
    }
    ok_fw = 1;
    return 0;
}
int g9_afscope_apply(const g9_afscope_cfg *c)
{
    if (!c) return G9P_ERR_ARG;
    if (c->mag > 3 || c->hold > 1 || c->display > 2 || c->force_afs > 1) return G9P_ERR_ARG;
    p_memcpy(&cfg, c, sizeof cfg);
    return ok_fw ? 0 : G9P_ERR_VERSION;
}
static void restore_mag(void)                           /* UI task */
{
    if (mag_saved >= 0) {
        if (p_peek16(S_MFA_MAG) != (u16)mag_saved) fw(FW_MFA_MAG, (u32)mag_saved);
        mag_saved = -1;
    }
}
static void close_ours(void)                            /* UI task */
{
    if (opened && fw(FW_MFA_STATE, 0) != 0) fw(FW_MFA_CLOSE, 0);
    opened = 0;
    restore_mag();
}
int g9_afscope_active(void) { return opened && p_peek8(MFA_ST + 3) != 0; }

int g9_afscope_press(void)
{
    static const u16 MAG[4] = { 0, 300, 600, 1000 };
    if (!ok_fw || !cfg.enable) return G9P_ERR_STATE;
    if (opened && fw(FW_MFA_STATE, 0) == 0) { opened = 0; restore_mag(); }   /* the firmware closed it (half press, timer, mode change) */
    if (opened) {                                      /* second press */
        if (!cfg.hold) { close_ours(); return 0; }
        return 1;
    }
    if (fw(FW_MFA_STATE, 0) != 0) return G9P_ERR_STATE;  /* the user's own MF assist is open: leave it alone */
    u32 mode = cfg.display == 1 ? 2u : cfg.display == 2 ? 3u : fw(FW_MFA_MODESEL, 1);
    if (mode != 2 && mode != 3) return G9P_ERR_STATE;
    if (cfg.mag) {
        mag_saved = p_peek16(S_MFA_MAG);
        if (mag_saved != MAG[cfg.mag]) fw(FW_MFA_MAG, MAG[cfg.mag]);
    }
    u32 r = call5(FW_MFA_OPEN, mode, 1, 0, 0, 0);       /* same entry and cause as the stock "AF Mode/MF" Fn in MF (0x2186a2) */
    if (r == 0 && cfg.force_afs && p_peek8(FOCUS_EFF) == 4 && fw(FW_RECORDING, 0) == 0 && p_peek8(S_DZOOM) == 0
        && fw(FW_ZOOMSTATE, 0) == 0 && fw(FW_MFA_STATE, 0) == 0) {
        p_poke8(MFA_ST + 2, 1);                         /* cause "button" (no 10 s ring timer), as 0x292b94 stores it */
        p_call(FW_MFA_RAW | 1u, mode, (u32)(int)(i16)p_peek16(S_MFA_X), (u32)(int)(i16)p_peek16(S_MFA_Y), 0);
        r = p_peek8(MFA_ST + 3) == mode;
    }
    if (!r || p_peek8(MFA_ST + 3) == 0) { restore_mag(); return G9P_ERR_STATE; }
    opened = 1;
    return 1;
}
int g9_afscope_release(void)
{
    if (!opened || !cfg.hold) return 0;
    close_ours();
    return 1;
}
static u32 remove_job(u32 a0, u32 a1, u32 a2, u32 a3) { (void)a0; (void)a1; (void)a2; (void)a3; close_ours(); return 0; }
int g9_afscope_remove(void)
{
    cfg.enable = 0;
    if (opened || mag_saved >= 0) {
        if (p_ui_call((u32)&remove_job, 0, 0, 0, 0) < 0) return G9P_ERR_STATE;   /* keep state so a later remove can retry */
    }
    return 0;
}
