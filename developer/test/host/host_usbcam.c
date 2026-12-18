/* host test for src/usbcam.c pure logic (compiled with -DUCAM_HOST): pick_slot clamp, arena_ok overflow,
 * sl_flush underflow. Includes usbcam.c so the static functions are reachable; plat.h functions are stubbed. */
#include <stdio.h>
#include <string.h>
#include "../src/usbcam.c"

static u32 g_list_n, g_h, g_sz;
u32 p_peek32(u32 a)
{
    if (a == UCAM_MEMBLK_LIST) return g_list_n;
    if (a == UCAM_MEMBLK_LIST + 8u) return g_h;      /* entry 0: +4 id, +8 handle, +12 size */
    if (a == UCAM_MEMBLK_LIST + 12u) return g_sz;
    return 0;
}
u16 p_peek16(u32 a) { (void)a; return 0; }
u8 p_peek8(u32 a) { (void)a; return 0; }
void p_poke32(u32 a, u32 v) { (void)a; (void)v; }
void p_poke8(u32 a, u8 v) { (void)a; (void)v; }
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
void p_code_patch(u32 a, const u8 *b, u32 n) { (void)a; (void)b; (void)n; }
int p_arena_free(void) { return 0; }
int p_recording(void) { return 0; }
u32 p_ticks(void) { return 0; }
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

    if (!fails) printf("PASS usbcam\n");
    return fails ? 1 : 0;
}
