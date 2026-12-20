/* host test: g9menu.c fn_apply must report AF-scope init/apply failure instead of claiming NOVA Fn is active; A/B button swap. */
#include <stdio.h>
#include <string.h>
#include "g9ports.h"
#include "feat.h"
#include "g9menu.h"

/* stubs for the non-ARM build pieces used by fn_apply */
config cfg;
char *s_cat(char *d, const char *s) { while (*d) d++; while ((*d = *s++)) d++; return d; }
u8 p_peek8(u32 a) { (void)a; return 0; }
void p_poke8(u32 a, u8 v) { (void)a; (void)v; }
void *p_memset(void *d, int c, u32 n) { return memset(d, c, n); }
static int af_init_rc = -1, fn_apply_rc = 0, fn_remove_calls;
static int af_remove_rc = 0, af_remove_calls, af_apply_calls;
static int night_active_stub, night_remove_calls, night_poll_calls;
int g9_fnx_init(void) { return 0; }
int g9_fnx_apply(const g9_fnx_cfg *c) { (void)c; return fn_apply_rc; }
void g9_fnx_remove(void) { fn_remove_calls++; }
int g9_fnx_oplock(void) { return 0; }
int g9_afscope_init(void) { return af_init_rc; }
int g9_afscope_apply(const g9_afscope_cfg *c) { (void)c; af_apply_calls++; return 0; }
int g9_afscope_remove(void) { af_remove_calls++; return af_remove_rc; }
int fn_extra_set(int (*h)(int code)) { (void)h; return 0; }
int g9_fn_run(int id, int p) { (void)id; (void)p; return 1; }
void g9_fn_set_hold_id(int id) { (void)id; }
volatile u32 g9_fn_hold_mask;
void menu_toast(const char *s, u32 ms) { (void)s; (void)ms; }
void feat_note(const char *s, u32 ms) { (void)s; (void)ms; }
void nova_request_open(void) {}
int g9_ae_init(void) { return 0; } int g9_ae_apply(const g9_ae_cfg *c) { (void)c; return 0; } void g9_ae_remove(void) {}
int g9_night_init(void) { return 0; } int g9_night_apply(const g9_night_cfg *c) { (void)c; night_active_stub = 1; return 0; }
void g9_night_remove(void) { night_remove_calls++; night_active_stub = 0; } void g9_night_poll(void) { night_poll_calls++; }
int g9_night_active(void) { return night_active_stub; }
int g9cs_init(void) { return 0; } int g9cs_save(int s, int w) { (void)s; (void)w; return 0; } int g9cs_check(int s) { (void)s; return 0; }
int g9cs_delete(int s) { (void)s; return 0; }
int g9cs_scratch_busy(void) { return 0; }
void pages_lang_names(void) {}

/* Pull in the real menu code (non-ARM build would define its own stubs, so provide them above with __arm__ guard bypassed). */
#define __arm__ 1
#include "../src/g9menu.c"
#undef __arm__

int main(void)
{
    memset(&cfg, 0, sizeof cfg);
    cfg.g9_fna_btn = 2; cfg.g9_fna_fn = 1;   /* Fn1 -> AF point scope (id 1) */
    fn_on_any = 0; fn_slot[0] = fn_slot[1] = -1;
    int r = fn_apply();
    if (r == 0 || fn_on_any != 0 || af_apply_calls != 0 || strstr(g9p_status(), "AF scope") == 0) {
        printf("FAIL g9menufn r=%d on=%d afapply=%d status=%s\n", r, fn_on_any, af_apply_calls, g9p_status());
        return 1;
    }
    /* a non-AF function must still work when AF scope signatures differ */
    af_init_rc = 0; cfg.g9_fna_fn = 2; /* Night mode */
    int r2 = fn_apply();
    if (r2 < 0) { printf("FAIL g9menufn non-AF r=%d status=%s\n", r2, g9p_status()); return 1; }

    /* Hold release exists only on Fn1/Fn2: an AF scope on Fn3 must not stay open without a release path */
    memset(&cfg, 0, sizeof cfg);
    af_init = 1; af_remove_rc = 0; af_apply_calls = 0; af_remove_calls = 0; fn_slot[0] = fn_slot[1] = -1; fn_on_any = 0;
    cfg.g9_fna_btn = 3; cfg.g9_fna_fn = 1; cfg.g9_af_hold = 1;
    int r3 = fn_apply();
    if (r3 >= 0 || fn_slot[0] != -1 || g9_fn_hold_mask != 0 || strstr(g9p_status(), "Hold needs Fn1 or Fn2") == 0) {
        printf("FAIL g9menufn hold r=%d slot=%d mask=%u status=%s\n", r3, fn_slot[0], (unsigned)g9_fn_hold_mask, g9p_status());
        return 1;
    }
    cfg.g9_af_hold = 0;
    int r4 = fn_apply();
    if (r4 != 0 || fn_slot[0] != 2) { printf("FAIL g9menufn fn3 toggle r=%d slot=%d status=%s\n", r4, fn_slot[0], g9p_status()); return 1; }
    cfg.g9_af_hold = 1; cfg.g9_fna_btn = 1;
    int r5 = fn_apply();
    if (r5 != 0 || g9_fn_hold_mask != K_FN1) { printf("FAIL g9menufn fn1 hold r=%d mask=%u status=%s\n", r5, (unsigned)g9_fn_hold_mask, g9p_status()); return 1; }

    /* A and B may swap their buttons in one step: release both slots before taking them again */
    memset(&cfg, 0, sizeof cfg); fn_slot[0] = fn_slot[1] = -1; fn_on_any = 0;
    cfg.g9_fna_btn = 1; cfg.g9_fna_fn = 2; cfg.g9_fnb_btn = 2; cfg.g9_fnb_fn = 2;
    int r6 = fn_apply();
    if (r6 != 0 || fn_slot[0] != 0 || fn_slot[1] != 1) { printf("FAIL g9menufn swap1 r=%d slots=%d,%d status=%s\n", r6, fn_slot[0], fn_slot[1], g9p_status()); return 1; }
    cfg.g9_fna_btn = 2; cfg.g9_fnb_btn = 1;
    int r7 = fn_apply();
    if (r7 != 0 || fn_slot[0] != 1 || fn_slot[1] != 0) { printf("FAIL g9menufn swap2 r=%d slots=%d,%d status=%s\n", r7, fn_slot[0], fn_slot[1], g9p_status()); return 1; }

    /* Fn night mode toggles the module state without the menu flags: menu glue must follow g9_night_active() */
    memset(&cfg, 0, sizeof cfg); fn_slot[0] = fn_slot[1] = -1; fn_on_any = 0; night_on = 0; night_active_stub = 1; night_poll_calls = 0;
    if (strcmp(g9p_inf_night(0), "On") != 0) { printf("FAIL g9menufn night info %s\n", g9p_inf_night(0)); return 1; }
    g9p_tick(1000, 1);
    if (night_poll_calls == 0) { printf("FAIL g9menufn night poll\n"); return 1; }
    g9p_remove_all();
    if (night_active_stub != 0 || night_remove_calls == 0) { printf("FAIL g9menufn night remove\n"); return 1; }

    /* pending AF-scope removal stays retryable through g9p_tick until the UI queue succeeds */
    af_init = 0; af_remove_rc = -1; af_remove_calls = 0; af_wanted = 0;
    g9p_tick(1200, 0);
    if (af_remove_calls == 0 || af_init != 0) { printf("FAIL g9menufn af retry1 calls=%d init=%d\n", af_remove_calls, af_init); return 1; }
    af_remove_rc = 0;
    g9p_tick(1500, 0);
    if (af_init != 1) { printf("FAIL g9menufn af retry2 init=%d\n", af_init); return 1; }
    printf("PASS g9menufn\n");
    return 0;
}
