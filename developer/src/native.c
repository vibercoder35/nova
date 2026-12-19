/* NOVA <-> native camera UI integration, firmware v1.2.  See native.h and map/native-integration.md (pass night2MENU).
 * Freestanding C (ARMv7 Thumb-2), no libc.  Uses only plat.h (p_peek/p_poke/p_code_patch/p_call/p_ticks) and the
 * kernel IRQ lock from the loader SDK (gx80.h). */
#include "native.h"
#include "gx80.h"

#define DMB() __asm volatile("dmb ish" ::: "memory")

/* ------------------------------------------------------------------------------------------------------------------
 * Thumb-2 branch helpers
 * ------------------------------------------------------------------------------------------------------------------ */
static int enc_branch(u32 at, u32 to, int link, u8 out[4])    /* BL (link=1) or B.W (link=0) at 'at' to Thumb 'to' */
{
    int off = (int)((to & ~1u) - (at + 4));
    if (off < -0x1000000 || off > 0xfffffe) return -1;
    u32 o = (u32)off, s = (o >> 24) & 1, i1 = (o >> 23) & 1, i2 = (o >> 22) & 1;
    u16 h1 = (u16)(0xf000 | (s << 10) | ((o >> 12) & 0x3ff));
    u16 h2 = (u16)((link ? 0xd000 : 0x9000) | (((~(i1 ^ s)) & 1) << 13) | (((~(i2 ^ s)) & 1) << 11) | ((o >> 1) & 0x7ff));
    out[0] = (u8)h1; out[1] = (u8)(h1 >> 8); out[2] = (u8)h2; out[3] = (u8)(h2 >> 8);
    return 0;
}
static u32 dec_bl(u32 at)                                         /* target of a Thumb BL at 'at', or 0 if it is none */
{
    u16 h1 = p_peek16(at), h2 = p_peek16(at + 2);
    if ((h1 & 0xf800) != 0xf000 || (h2 & 0xd000) != 0xd000) return 0;
    u32 s = (h1 >> 10) & 1, j1 = (h2 >> 13) & 1, j2 = (h2 >> 11) & 1, i1 = !(j1 ^ s), i2 = !(j2 ^ s);
    u32 imm = (s << 24) | (i1 << 23) | (i2 << 22) | ((u32)(h1 & 0x3ff) << 12) | ((u32)(h2 & 0x7ff) << 1);
    if (s) imm |= 0xfe000000u;
    return at + 4 + imm;
}
static int same(u32 addr, const u8 *b, u32 n) { for (u32 i = 0; i < n; i++) if (p_peek8(addr + i) != b[i]) return 0; return 1; }
static void save(u32 addr, u8 *b, u32 n) { for (u32 i = 0; i < n; i++) b[i] = p_peek8(addr + i); }

/* ==================================================================================================================
 * C. Run code in the UI task
 *    Site 0xa355c in the UI loop 0xa3544 (task 210): "bl 0x2b903e" = msg_recv(0x9e, sp, timeout).  The loop treats
 *    0 = message in buf (20 bytes), -1/-2 = error/timeout (then it synthesises {0x9e,0xd2,0xd2003,0,0}, the idle tick).
 *    nv_ui_recv() keeps that contract exactly; it only slices long waits so that queued jobs run within ~30 ms.
 * ================================================================================================================== */
#define UI_SITE      0xa355cu
#define FW_MSG_RECV  0x2b903eu
#define FW_MSG_SEND  0x2b8f1cu
typedef struct { u32 fn, a[4]; volatile u32 seq, done, ret; } ui_job;
static ui_job ui_q[UI_QLEN];
static volatile u32 ui_head, ui_tail;            /* head: producers (IRQ-locked), tail: UI task only */
static volatile u32 ui_seq, ui_done_count, ui_active;
static volatile u32 ui_sp_hint;                  /* stack pointer of the UI task seen in the hook (deadlock guard) */
static u8 ui_orig[4];

static void ui_run_jobs(void)
{
    while (ui_tail != ui_head) {
        DMB();
        ui_job *j = &ui_q[ui_tail & (UI_QLEN - 1)];
        u32 r = p_call(j->fn, j->a[0], j->a[1], j->a[2], j->a[3]);
        j->ret = r; DMB(); j->done = j->seq;
        ui_tail = ui_tail + 1; ui_done_count = ui_done_count + 1;
    }
}
/* called by the UI task instead of msg_recv (0x2b903e): same arguments, same return values */
__attribute__((used, noinline)) int nv_ui_recv(int mbx, void *buf, int tmo)
{
    int (*recv)(int, void *, int) = (int (*)(int, void *, int))(FW_MSG_RECV | 1);
    u32 sp; __asm volatile("mov %0, sp" : "=r"(sp)); ui_sp_hint = sp;
    ui_run_jobs();
    if (tmo == 0) { int r = recv(mbx, buf, 0); ui_run_jobs(); return r; }
    u32 t0 = p_ticks();
    for (;;) {
        int left = tmo;                                         /* tmo < 0: wait forever */
        if (tmo > 0) { u32 el = p_ticks() - t0; if (el >= (u32)tmo) return -2; left = tmo - (int)el; }
        int slice = (left < 0 || left > UI_POLL_MS) ? UI_POLL_MS : left;
        int r = recv(mbx, buf, slice);
        ui_run_jobs();
        if (r != -2) return r;                                  /* message (0) or error (-1): hand it to the loop */
        if (slice == left && tmo > 0) return -2;                /* the firmware's own timeout expired */
    }
}
int ui_hook_active(void) { return (int)ui_active; }
int ui_hook_enable(void)
{
    u8 b[4];
    if (ui_active) return 0;
    if (dec_bl(UI_SITE) != FW_MSG_RECV) return -1;             /* not the expected "bl 0x2b903e" */
    if (enc_branch(UI_SITE, (u32)&nv_ui_recv, 1, b)) return -2;
    save(UI_SITE, ui_orig, 4);                                  /* 15 f2 6f fd on v1.2 */
    ui_head = ui_tail = 0; ui_active = 1; DMB();
    p_code_patch(UI_SITE, b, 4);
    return 0;
}
void ui_hook_disable(void)
{
    u8 b[4];
    if (!ui_active) return;
    if (enc_branch(UI_SITE, (u32)&nv_ui_recv, 1, b) == 0 && same(UI_SITE, b, 4)) p_code_patch(UI_SITE, ui_orig, 4);
    ui_active = 0;                    /* the UI task may still be blocked inside nv_ui_recv: it returns normally */
}
int ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3)
{
    if (!ui_active) return -1;
    u32 irq = irq_lock();
    if (ui_head - ui_tail >= UI_QLEN) { irq_restore(irq); return -2; }
    u32 s = (ui_seq % 0x7fffffffu) + 1; ui_seq = s;          /* tickets 1..0x7fffffff */
    ui_job *j = &ui_q[ui_head & (UI_QLEN - 1)];
    j->fn = fn; j->a[0] = a0; j->a[1] = a1; j->a[2] = a2; j->a[3] = a3; j->seq = s; j->done = 0;
    DMB(); ui_head = ui_head + 1;
    irq_restore(irq);
    return (int)s;
}
int ui_wait(int ticket, u32 timeout_ms, u32 *ret, void (*sleep_ms)(u32))
{
    u32 sp; __asm volatile("mov %0, sp" : "=r"(sp));
    u32 d = sp > ui_sp_hint ? sp - ui_sp_hint : ui_sp_hint - sp;
    if (ui_sp_hint && d < 0x4000) return -2;                    /* we are on the UI task's stack */
    u32 t0 = p_ticks();
    for (;;) {
        int found = 0;
        for (int i = 0; i < UI_QLEN; i++) {
            ui_job *j = &ui_q[i];
            if (j->seq != (u32)ticket) continue;
            found = 1;
            if (j->done == j->seq) { DMB(); if (ret) *ret = j->ret; return 0; }
        }
        if (!found) return -3;
        if (p_ticks() - t0 >= timeout_ms) return -1;
        if (sleep_ms) sleep_ms(5);
    }
}
void ui_wake(void)                    /* identical to what the UI loop synthesises on a receive timeout (0xa35ca) */
{
    int (*send)(u32, u32, u32, u32, u32, u32, u32, int) = (int (*)(u32, u32, u32, u32, u32, u32, u32, int))(FW_MSG_SEND | 1);
    send(0x9e, 0x9e, 0xd2, 0, 0xd2003, 0, 0, 10);              /* task context only (allocates a pool-1 block) */
}
u32 ui_jobs_done(void) { return ui_done_count; }

/* ==================================================================================================================
 * A. Cinelike D (8) / Cinelike V (9) in the native Photo Style menu
 * ================================================================================================================== */
#define STYLE_LIST_ORIG  0x0061fb3au      /* {0..7, 0xffff} in program rodata, followed by other data: not extensible */
#define LIVE_MODE        0x01f56a58u      /* live copy of the current mode descriptor (0x148 bytes, copied by 0x376860) */
#define MENU_LIST_ORIG   0x01d22594u      /* .data: value list of menu item 0x32 (8 entries + 0xffff) */
#define STYLE_MIRROR     0x01f60229u      /* 0x1f600c8+0x161 */
#define FW_STYLE_SET     0x392078u        /* setter(style, 0): mirrors, U 0x40079 (+0x40273 in movie modes), apply flag */
/* descriptor words +0x48 that hold 0x61fb3a (all 40 found by an exhaustive word search of program) */
static const u32 DESC_REF[40] = {
    0x61b888, 0x61b9d0, 0x61bb18, 0x61bc60, 0x61c2c8, 0x61c410, 0x61c558, 0x61c6a0, 0x61c7e8, 0x61c930,
    0x61ca78, 0x61cbc0, 0x61cd08, 0x61ce50, 0x61cf98, 0x61d0e0, 0x61d228, 0x61d370, 0x61d4b8, 0x61d600,
    0x61d748, 0x61d890, 0x61d9d8, 0x61db20, 0x61e188, 0x61e2d0, 0x61e418, 0x61e560, 0x61e6a8, 0x61e7f0,
    0x61e938, 0x61ea80, 0x61ebc8, 0x61ed10, 0x61ee58, 0x61efa0, 0x61f0e8, 0x61f230, 0x61f378, 0x61f4c0 };
/* words holding 0x1d22594: literal pools inside program code (patched with p_code_patch) ... */
static const u32 MENU_REF_CODE[8] = { 0x20828c, 0x2086a0, 0x3870c8, 0x38905c, 0x3a140c, 0x3a1a44, 0x3bc064, 0x3c4480 };
/* ... and .data words: list-of-lists 0x1d2257c entry 0 (+4), Q.MENU key/list tables (key 0x01040032) */
static const u32 MENU_REF_DATA[5] = { 0x1d22580, 0x1d24288, 0x1d24428, 0x1d24558, 0x1d245c8 };

static const u16 nv_allowed[12] __attribute__((aligned(4))) = { 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0xffff, 0 };
static u8 nv_menu[11 * 8] __attribute__((aligned(4)));          /* {u16 value, u8 state, u8 type, u32 sub} x 10 + end */
static u32 cine_desc_mask[2], cine_menu_mask;
static volatile u32 cine_on;

int cinelike_active(void) { return (int)cine_on; }
int cinelike_current_style(void) { return p_peek8(STYLE_MIRROR); }
int cinelike_enable(void)
{
    static const u8 ORDER[10] = { 0, 1, 2, 3, 4, 5, 6, 8, 9, 7 };  /* Panasonic order: Cinelike D/V before Custom */
    if (cine_on) return 0;
    /* b20 (D.26): a reference still pointing into NOVA's memory is a leftover of an earlier NOVA (b17/b18 after a
     * power-switch restart: their journal could overflow) -> put the stock list back before checking */
    for (int i = 0; i < 40; i++) { u32 v = p_peek32(DESC_REF[i]); if (v >= 0x7d0000u && v < 0x920000u) p_poke32(DESC_REF[i], STYLE_LIST_ORIG); }
    { u32 v = p_peek32(LIVE_MODE + 0x48); if (v >= 0x7d0000u && v < 0x920000u) p_poke32(LIVE_MODE + 0x48, STYLE_LIST_ORIG); }
    for (int i = 0; i < 8; i++) { u32 v = p_peek32(MENU_REF_CODE[i]), o = MENU_LIST_ORIG; if (v >= 0x7d0000u && v < 0x920000u) p_code_patch(MENU_REF_CODE[i], (const u8 *)&o, 4); }
    for (int i = 0; i < 5; i++) { u32 v = p_peek32(MENU_REF_DATA[i]); if (v >= 0x7d0000u && v < 0x920000u) p_poke32(MENU_REF_DATA[i], MENU_LIST_ORIG); }
    /* 1. check everything before changing anything */
    for (u32 i = 0; i < 9; i++) if (p_peek16(STYLE_LIST_ORIG + 2 * i) != (i < 8 ? i : 0xffff)) return -1;
    for (u32 i = 0; i < 9; i++) {                               /* original menu list: values 0..7, type 1, no sub */
        u32 e = MENU_LIST_ORIG + 8 * i;
        if (p_peek16(e) != (i < 8 ? i : 0xffff)) return -2;
        if (i < 8 && (p_peek8(e + 3) != 1 || p_peek32(e + 4) != 0)) return -2;
    }
    int nd = 0; for (int i = 0; i < 40; i++) if (p_peek32(DESC_REF[i]) == STYLE_LIST_ORIG) nd++;
    if (nd != 40) return -3;
    for (int i = 0; i < 8; i++) if (p_peek32(MENU_REF_CODE[i]) != MENU_LIST_ORIG) return -4;
    for (int i = 0; i < 5; i++) if (p_peek32(MENU_REF_DATA[i]) != MENU_LIST_ORIG) return -4;
    /* 2. build the new menu list: copies of the original rows (current state bytes), 8 and 9 cloned from row 6 */
    for (int k = 0; k < 10; k++) {
        u32 src = MENU_LIST_ORIG + 8 * (ORDER[k] < 8 ? ORDER[k] : 6);
        u8 *d = &nv_menu[8 * k];
        for (int b = 0; b < 8; b++) d[b] = p_peek8(src + (u32)b);
        d[0] = ORDER[k]; d[1] = 0; if (ORDER[k] >= 8) d[2] = 4;
    }
    for (int b = 0; b < 8; b++) nv_menu[80 + b] = 0; nv_menu[80] = 0xff; nv_menu[81] = 0xff;
    DMB();
    /* 3. allowed lists: every mode descriptor, then the live copy of the current mode */
    cine_desc_mask[0] = cine_desc_mask[1] = 0;
    for (int i = 0; i < 40; i++) { p_poke32(DESC_REF[i], (u32)nv_allowed); cine_desc_mask[i >> 5] |= 1u << (i & 31); }
    if (p_peek32(LIVE_MODE + 0x48) == STYLE_LIST_ORIG) p_poke32(LIVE_MODE + 0x48, (u32)nv_allowed);
    /* 4. menu value list (Photo Style screen, its left/right selector, Q.MENU, popup 0x3a17be, quick-set overlays) */
    cine_menu_mask = 0;
    for (int i = 0; i < 8; i++) { u32 v = (u32)nv_menu; p_code_patch(MENU_REF_CODE[i], (const u8 *)&v, 4); cine_menu_mask |= 1u << i; }
    for (int i = 0; i < 5; i++) { p_poke32(MENU_REF_DATA[i], (u32)nv_menu); cine_menu_mask |= 0x100u << i; }
    cine_on = 1;
    return 0;
}
int cinelike_disable(int fallback)
{
    int rc = 0;
    if (!cine_on) return 0;
    int st = p_peek8(STYLE_MIRROR);
    if (st == 8 || st == 9) {                                   /* leave no unselectable value behind */
        if (fallback < 0 || fallback > 7) fallback = 0;
        if (ui_call(FW_STYLE_SET | 1, (u32)fallback, 0, 0, 0) <= 0) rc = -1;
    }
    u32 v = MENU_LIST_ORIG;
    for (int i = 0; i < 8; i++) if ((cine_menu_mask >> i & 1) && p_peek32(MENU_REF_CODE[i]) == (u32)nv_menu) p_code_patch(MENU_REF_CODE[i], (const u8 *)&v, 4);
    for (int i = 0; i < 5; i++) if ((cine_menu_mask >> (8 + i) & 1) && p_peek32(MENU_REF_DATA[i]) == (u32)nv_menu) p_poke32(MENU_REF_DATA[i], MENU_LIST_ORIG);
    for (int i = 0; i < 40; i++) if ((cine_desc_mask[i >> 5] >> (i & 31) & 1) && p_peek32(DESC_REF[i]) == (u32)nv_allowed) p_poke32(DESC_REF[i], STYLE_LIST_ORIG);
    if (p_peek32(LIVE_MODE + 0x48) == (u32)nv_allowed) p_poke32(LIVE_MODE + 0x48, STYLE_LIST_ORIG);
    cine_menu_mask = 0; cine_desc_mask[0] = cine_desc_mask[1] = 0;
    cine_on = 0;                       /* nv_menu / nv_allowed stay resident: a menu that is open keeps a pointer */
    return rc;
}

/* ==================================================================================================================
 * B1. Fn button: entry of the function-code executor 0x217e3a ("push {r4,r5,r6,lr}; movs r4,#1")
 * ================================================================================================================== */
#define FN_SITE   0x217e3au
#define FN_BACK   0x217e3fu                /* "mov r5, r0" (Thumb) */
#define FN_MIRROR 0x01f6028fu              /* 0x1f600c8+0x1c7: 13 REC slots */
#define FN_U      0x000400dfu
static const u8 FN_ORIG[4] = { 0x70, 0xb5, 0x01, 0x24 };
static void (*volatile fn_handler)(int);
static volatile u32 fn_on, fn_calls;
static int fn_slot = -1; static u8 fn_saved_m;
static int (*volatile fn_extra)(int code);       /* G9P: NOVA Fn A / B codes 0x63 / 0x64 (g9menu.c) */

__attribute__((used, noinline)) int nv_fn_filter(int code)       /* UI task; 1 = consumed */
{
    void (*h)(int) = fn_handler;
    if ((code == 0x63 || code == 0x64) && fn_on) { int (*e)(int) = fn_extra; if (e && e(code)) { fn_calls++; return 1; } return 0; }   /* G9P */
    if (code != NV_FN_CODE || !h || !fn_on) return 0;
    fn_calls++; h(code); return 1;
}
/* entered by b.w from 0x217e3a with r0 = function code, lr = caller's return address */
__asm__(
    "  .section .text.nv_fn_tramp,\"ax\",%progbits\n"
    "  .syntax unified\n  .thumb\n  .align 2\n"
    "  .global nv_fn_tramp\n  .type nv_fn_tramp, %function\n  .thumb_func\n"
    "nv_fn_tramp:\n"
    "  push {r0, r1, r2, r3, r4, lr}\n"      /* 6 words: keeps 8-byte stack alignment */
    "  bl nv_fn_filter\n"
    "  cmp r0, #0\n"
    "  pop {r0, r1, r2, r3, r4, lr}\n"
    "  bne 1f\n"
    "  push {r4, r5, r6, lr}\n"              /* the two displaced instructions */
    "  movs r4, #1\n"
    "  movw r12, #0x7e3f\n"
    "  movt r12, #0x0021\n"                  /* 0x217e3f */
    "  bx r12\n"
    "1:movs r0, #1\n"                        /* like the executor's normal return value */
    "  bx lr\n"
    "  .size nv_fn_tramp, .-nv_fn_tramp\n"
    "  .text\n");
extern void nv_fn_tramp(void);

int fn_hook_enable(void (*handler)(int code))
{
    u8 b[4];
    fn_handler = handler;
    if (fn_on) return 0;
    if (!same(FN_SITE, FN_ORIG, 4)) return -1;
    if (enc_branch(FN_SITE, (u32)&nv_fn_tramp, 0, b)) return -2;
    fn_on = 1; DMB();
    p_code_patch(FN_SITE, b, 4);
    return 0;
}
void fn_hook_disable(void)
{
    u8 b[4];
    if (fn_extra) { fn_handler = 0; return; }        /* G9P: NOVA Fn A / B still need the hook; NV_FN_CODE is no longer consumed */
    if (!fn_on) return;
    if (enc_branch(FN_SITE, (u32)&nv_fn_tramp, 0, b) == 0 && same(FN_SITE, b, 4)) p_code_patch(FN_SITE, FN_ORIG, 4);
    fn_on = 0;
}
int fn_extra_set(int (*h)(int code))             /* G9P: handler for codes 0x63 / 0x64 (0 = none); installs / removes the hook */
{
    u8 b[4];
    fn_extra = h; DMB();
    if (!h) { if (!fn_handler) fn_hook_disable(); return 0; }
    if (fn_on) return 0;
    if (!same(FN_SITE, FN_ORIG, 4)) { fn_extra = 0; return -1; }
    if (enc_branch(FN_SITE, (u32)&nv_fn_tramp, 0, b)) { fn_extra = 0; return -2; }
    fn_handler = 0; fn_on = 1; DMB();
    p_code_patch(FN_SITE, b, 4);
    return 0;
}
int fn_assign(int slot)
{
    if (slot < 0 || slot > 12) return -1;
    if (fn_slot == slot) return 0;
    fn_unassign();
    u8 m = p_peek8(FN_MIRROR + (u32)slot), u = p_peek8(FN_U + (u32)slot);
    if (m > 0x67 || u > 0x67) return -2;                        /* not a function code: leave it */
    fn_saved_m = m; fn_slot = slot;
    p_poke8(FN_MIRROR + (u32)slot, NV_FN_CODE);      /* working copy only (the UI reads it); the saved settings area is not touched, so nothing persists */
    return 0;
}
void fn_unassign(void)
{
    if (fn_slot < 0) return;
    if (p_peek8(FN_MIRROR + (u32)fn_slot) == NV_FN_CODE) p_poke8(FN_MIRROR + (u32)fn_slot, fn_saved_m);
    fn_slot = -1;
}

/* ==================================================================================================================
 * B2. Setup menu row 0xcf (handler 0x232078: mov r0,r1; bl 0x215e8e; movs r1,#1; movs r0,#0; bl 0x3b81aa; b 0x2322e0)
 * ================================================================================================================== */
#define SETUP_SITE 0x232082u
#define SETUP_FN   0x3b81aau
static void (*volatile setup_handler)(void);
static volatile u32 setup_on;
static u8 setup_orig[4];
__attribute__((used, noinline)) void nv_setup_entry(u32 a0, u32 a1)   /* UI task, menu context saved by 0x215e8e */
{
    void (*h)(void) = setup_handler;
    if (h) h(); else p_call(SETUP_FN | 1, a0, a1, 0, 0);
}
int setup_hook_enable(void (*handler)(void))
{
    u8 b[4];
    setup_handler = handler;
    if (setup_on) return 0;
    if (dec_bl(SETUP_SITE) != SETUP_FN) return -1;
    if (enc_branch(SETUP_SITE, (u32)&nv_setup_entry, 1, b)) return -2;
    save(SETUP_SITE, setup_orig, 4);
    setup_on = 1; DMB();
    p_code_patch(SETUP_SITE, b, 4);
    return 0;
}
void setup_hook_disable(void)
{
    u8 b[4];
    if (!setup_on) return;
    if (enc_branch(SETUP_SITE, (u32)&nv_setup_entry, 1, b) == 0 && same(SETUP_SITE, b, 4)) p_code_patch(SETUP_SITE, setup_orig, 4);
    setup_on = 0;
}
