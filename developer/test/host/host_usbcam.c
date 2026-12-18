/* host test for src/usbcam.c pure logic (compiled with -DUCAM_HOST): pick_slot clamp, arena_ok overflow,
 * sl_flush underflow, raw listener NULL/slot bounds, HPD/FMT ownership + heal stage 3 + TV-condition clear on stop.
 * Includes usbcam.c so the static functions are reachable; plat.h functions are stubbed. */
#include <stdio.h>
#include <string.h>
#include "../src/usbcam.c"

static u32 g_list_n, g_h, g_sz;
static u8 g_hpd[4], g_fmt[4], g_hpd_byte, g_cond2;
static u32 g_tick, g_cond_set_calls;
u32 p_peek32(u32 a)
{
    if (a == UCAM_MEMBLK_LIST) return g_list_n;
    if (a == UCAM_MEMBLK_LIST + 8u) return g_h;      /* entry 0: +4 id, +8 handle, +12 size */
    if (a == UCAM_MEMBLK_LIST + 12u) return g_sz;
    if (a == UCAM_FW_CONDFLAGS + 8u) return g_cond2;
    return 0;
}
u16 p_peek16(u32 a) { (void)a; return 0; }
u8 p_peek8(u32 a)
{
    if (a >= UCAM_HPD_SITE && a < UCAM_HPD_SITE + 4u) return g_hpd[a - UCAM_HPD_SITE];
    if (a >= UCAM_FMT_SITE && a < UCAM_FMT_SITE + 4u) return g_fmt[a - UCAM_FMT_SITE];
    if (a == UCAM_FW_HDMI_HPD) return g_hpd_byte;
    return 0;
}
void p_poke32(u32 a, u32 v) { (void)a; (void)v; }
void p_poke8(u32 a, u8 v) { if (a == UCAM_FW_HDMI_HPD) g_hpd_byte = v; }
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3)
{
    (void)a2; (void)a3;
    if ((fn & ~1u) == UCAM_FW_COND_SET) { if (a0 == 2) { g_cond2 = (u8)a1; g_cond_set_calls++; } }
    return 0;
}
void p_code_patch(u32 a, const u8 *b, u32 n)
{
    if (a == UCAM_HPD_SITE && n == 4) memcpy(g_hpd, b, 4);
    if (a == UCAM_FMT_SITE && n == 4) memcpy(g_fmt, b, 4);
}
int p_arena_free(void) { return 0; }
int p_recording(void) { return 0; }
u32 p_ticks(void) { return g_tick; }
int ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return -1; }
int ui_hook_enable(void) { return -1; }
int ui_hook_active(void) { return 0; }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)

int main(void)
{
    /* arena_ok: overlap test must not overflow c + sz */
    g_list_n = 1; g_h = 0x8c000000u; g_sz = 0xf4000000u;    /* c = 0x0c000000, c + sz wraps to 0 */
    CHECK(arena_ok() == 0, "arena_ok huge size wrap");
    g_h = 0x80001000u; g_sz = 0x1000u;                      /* c = 0x1000: no overlap */
    CHECK(arena_ok() == 1, "arena_ok no overlap");
    g_h = 0x8c500000u; g_sz = 0x100u;                       /* c = 0x0c500000 inside [LO, HI) */
    CHECK(arena_ok() == 0, "arena_ok plain overlap");
    g_list_n = 33; CHECK(arena_ok() == 0, "arena_ok list count");
    g_list_n = 0;

    /* pick_slot: nslots / latest come from the host-writable header: clamp to the ring size */
    memset(&hdr_mem, 0, sizeof hdr_mem); prev_latest = NONE;
    H->nslots = 0xffffffffu; H->latest = NONE;
    CHECK(pick_slot() < UCAM_NSLOT_MAX, "pick_slot clamps huge nslots");
    H->nslots = 0x100u; H->latest = 0x50u;
    CHECK(pick_slot() < UCAM_NSLOT_MAX, "pick_slot clamps huge latest");
    H->nslots = 4; H->latest = 2;
    CHECK(pick_slot() == 3, "pick_slot normal next");
    H->nslots = 0; H->latest = NONE;
    CHECK(pick_slot() == 0, "pick_slot zero nslots");

    /* sl_flush: no newline in the buffer must not underflow sl_len */
    sl_len = 1400; memset(sl_buf, 'A', sl_len);
    sl_flush();
    CHECK(sl_len == 0, "sl_flush no-newline resets sl_len");
    /* complete lines: drops the oldest half at a line boundary */
    sl_len = 0; for (int i = 0; i < 250; i++) { sl_buf[sl_len++] = 'L'; sl_buf[sl_len++] = (char)('0' + i / 100); sl_buf[sl_len++] = (char)('0' + (i / 10) % 10); sl_buf[sl_len++] = (char)('0' + i % 10); sl_buf[sl_len++] = 'x'; sl_buf[sl_len++] = '\n'; }
    sl_flush();
    CHECK(sl_len == 744, "sl_flush keeps newest complete lines");
    CHECK(sl_buf[0] == 'L' && sl_buf[sl_len - 1] == '\n', "sl_flush output starts/ends at line bounds");

    /* raw_listener: NULL cap-info and a corrupted nslots must not read out of bounds */
    inited = 1; H->state = UCAM_ST_RUN; H->format = UCAM_FMT_NV16; H->dropped = 0; H->fw_frames = 0;
    raw_listener(0, 0, 0, NULL);
    CHECK(H->dropped == 1 && H->fw_frames == 1, "raw_listener drops NULL cap_info");
    H->nslots = 0xffffffffu; { u32 ci[3] = {0, 0, 0xdeadbeefu}; raw_listener(0, 0, 0, ci); }
    CHECK(H->dropped == 2, "raw_listener clamps huge nslots without reading past rbuf");
    H->state = UCAM_ST_OFF; inited = 0;

    /* HPD / FMT patch ownership, heal stage 3 and detach */
    memcpy(g_hpd, HPD_ORIG, 4); memcpy(g_fmt, FMT_ORIG, 4); g_hpd_byte = 0;
    att_on = 1; att_hpd_patched = 0; fmt_patched = 0; tvc_on = 0; g_tick = 5000; g_cond2 = 1;
    hpd_force(1); fmt_force(1);
    CHECK(att_hpd_patched == 1 && fmt_patched == 1 && memcmp(g_hpd, HPD_ON, 4) == 0 && memcmp(g_fmt, FMT_1080, 4) == 0,
          "hpd/fmt force patch stock sites and record ownership");
    heal_stage = 2; heal_t = 0; heal_enc_off = 0; g_tick = 2500;
    heal_step(g_tick);
    CHECK(heal_stage == 3 && att_hpd_patched == 1 && fmt_patched == 1 && memcmp(g_hpd, HPD_ON, 4) == 0 && memcmp(g_fmt, FMT_1080, 4) == 0,
          "heal stage 3 keeps ownership and active HPD/FMT patches");
    memcpy(g_hpd, HPD_ORIG, 4); memcpy(g_fmt, FMT_ORIG, 4);   /* firmware reverted the sites behind our back */
    hpd_force(1); fmt_force(1);
    CHECK(att_hpd_patched == 1 && fmt_patched == 1 && memcmp(g_hpd, HPD_ON, 4) == 0 && memcmp(g_fmt, FMT_1080, 4) == 0,
          "heal re-patches reverted sites and keeps ownership flags");
    att_saved[0] = 0; att_cfg[0] = 0; hpd_force(0); fmt_force(0);
    CHECK(att_hpd_patched == 0 && fmt_patched == 0 && memcmp(g_hpd, HPD_ORIG, 4) == 0 && memcmp(g_fmt, FMT_ORIG, 4) == 0,
          "detach restores our HPD/FMT patches");
    att_hpd_patched = 1; memcpy(g_hpd, (const u8[]){1, 2, 3, 4}, 4); hpd_force(0);
    CHECK(att_hpd_patched == 0 && g_hpd[0] == 1 && g_hpd[1] == 2 && g_hpd[2] == 3 && g_hpd[3] == 4,
          "hpd_force(0) leaves a foreign patch untouched");
    att_on = 0;

    /* pending stop must clear camera-mode condition 2 */
    inited = 1; H->state = UCAM_ST_RUN; H->format = UCAM_FMT_MJPEG; H->format = UCAM_FMT_MJPEG; pend = 1; tvc_on = 1; g_cond2 = 1; g_cond_set_calls = 0; g_tick = 100;
    CHECK(ucam_stop() == 0 && H->state == UCAM_ST_STOPPING && tvc_on == 0 && g_cond2 == 0 && g_cond_set_calls >= 1,
          "ucam_stop on a pending start clears the TV condition");
    tvc_on = 1; g_cond2 = 1; g_cond_set_calls = 0;
    finish_stop();
    CHECK(tvc_on == 0 && g_cond2 == 0 && H->state == UCAM_ST_OFF, "finish_stop also clears the TV condition");
    inited = 0;

    if (!fails) printf("PASS usbcam\n");
    return fails ? 1 : 0;
}
