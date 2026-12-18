/* host test for hud.c swap-funnel lock failure: no composition without the compositor lock. */
#include <stdio.h>
#include <string.h>
#include "hud.h"
#include "disp.h"
#include "../src/hud.c"

/* minimal platform stubs used by the kept functions */
u32 p_ticks(void) { return 0; }
u32 p_peek32(u32 a) { (void)a; return 0; }
u16 p_peek16(u32 a) { (void)a; return 0; }
u8 p_peek8(u32 a) { (void)a; return 0; }
void p_poke32(u32 a, u32 v) { (void)a; (void)v; }
void *p_memset(void *d, int c, u32 n) { return memset(d, c, n); }
void *p_memcpy(void *d, const void *s, u32 n) { return memcpy(d, s, n); }
void p_code_patch(u32 a, const u8 *b, u32 n) { (void)a; (void)b; (void)n; }
int disp_owned(void) { return 1; }
int disp_install(void) { return -1; }
void disp_remove(void) {}
int disp_installed(void) { return 0; }
void disp_recheck(void) {}
int disp_own(void) { return 0; }
void disp_release(int k, int a) { (void)k; (void)a; }
void disp_poll(u32 n) { (void)n; }
void disp_alive(void) {}
int disp_state(void) { return 0; }
u32 disp_front(void) { return 0; }
void disp_task_dead(void) {}
void disp_reset(void) {}
const disp_stats *disp_get_stats(void) { static disp_stats s; return &s; }
int disp_swap_pre(u32 e, u32 *i, u32 c) { (void)e; (void)i; (void)c; return 0; }
void disp_swap_post(u32 e, u32 *i, u32 c) { (void)e; (void)i; (void)c; }
u32 disp_vis_hook(u32 *v) { (void)v; return 0; }
int disp_setsrc(u32 *s, u32 cb, u32 site) { (void)s; (void)cb; (void)site; return 0; }
volatile u32 disp_sync_on = 1;
volatile u32 disp_release_wait_ms = 0;

static int fails, draws;
static void draw_cb(hud_elem *e, u32 *px, int w, int h, void *user)
{
    (void)e; (void)user; draws++;
    if (w > 0 && h > 0) px[0] = 0x11223344u;
}
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    memset(E, 0, sizeof E); n_elem = 0; installed = 1; hlock = 0; gui_got = 0; hook_busy = 0; swaps = 0;
    ST.skipped_nolock = 0; ST.composed = 0;
    hlock = 1;                                   /* another task holds the compositor lock */
    hud_swap_begin(OSD0);
    CHECK(ST.skipped_nolock == 1 && ST.composed == 0 && hook_busy == 1, "hud_swap_begin skips composition when lock_try fails");
    CHECK(gui_got == 0 && hlock == 1, "hud_swap_begin does not claim or release the lock");
    hud_swap_end(0);
    CHECK(hook_busy == 0 && hlock == 1, "hud_swap_end clears hook_busy and leaves a foreign lock held");
    hlock = 0;
    hud_swap_begin(OSD0);
    CHECK(gui_got == 1 && hlock == 1 && ST.skipped_nolock == 1, "hud_swap_begin takes a free lock");
    hud_swap_end(0);
    CHECK(gui_got == 0 && hlock == 0 && hook_busy == 0, "hud_swap_end releases our lock");
    /* single-buffer sprites (nbuf=1) must not be drawn while the compositor lock is held */
    memset(E, 0, sizeof E); n_elem = 0; installed = 1; cur_style = 0; hlock = 0; draws = 0;
    static u32 spr[16];
    hud_elem *e = hud_add(7, HUD_SLOT_FIXED, 4, 4, spr, 0, draw_cb, 0);
    CHECK(e != 0, "single-buffer HUD element added");
    if (e) { hud_show(e, 1); hud_place(e, 0, 0); }
    hlock = 1;
    hud_tick(0);
    CHECK(draws == 0 && e && e->dirty == 1 && e->seq == 0, "hud_tick skips single-buffer draw while lock is held");
    hlock = 0;
    hud_tick(0);
    CHECK(draws == 1 && e && e->dirty == 0 && e->seq == 1 && spr[0] == 0x11223344u, "hud_tick draws single-buffer sprite under lock");
    if (!fails) printf("PASS hud\n");
    return fails ? 1 : 0;
}
