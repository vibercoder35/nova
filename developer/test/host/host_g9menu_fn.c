/* host test: g9menu.c fn_apply must report AF-scope init/apply failure instead of claiming NOVA Fn is active. */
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
static int af_init_rc = -1, fn_apply_rc = 0, fn_remove_calls, af_apply_calls;
int g9_fnx_init(void) { return 0; }
int g9_fnx_apply(const g9_fnx_cfg *c) { (void)c; return fn_apply_rc; }
void g9_fnx_remove(void) { fn_remove_calls++; }
int g9_fnx_oplock(void) { return 0; }
int g9_afscope_init(void) { return af_init_rc; }
int g9_afscope_apply(const g9_afscope_cfg *c) { (void)c; af_apply_calls++; return 0; }
void g9_afscope_remove(void) {}
int fn_extra_set(int (*h)(int code)) { (void)h; return 0; }
int g9_fn_run(int id, int p) { (void)id; (void)p; return 1; }
void g9_fn_set_hold_id(int id) { (void)id; }
volatile u32 g9_fn_hold_mask;
void menu_toast(const char *s, u32 ms) { (void)s; (void)ms; }
void nova_request_open(void) {}
int g9_ae_init(void) { return 0; } int g9_ae_apply(const g9_ae_cfg *c) { (void)c; return 0; } void g9_ae_remove(void) {}
int g9_night_init(void) { return 0; } int g9_night_apply(const g9_night_cfg *c) { (void)c; return 0; } void g9_night_remove(void) {} void g9_night_poll(void) {}
int g9_night_active(void) { return 0; }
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
    printf("PASS g9menufn\n");
    return 0;
}
