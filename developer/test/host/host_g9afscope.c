/* Host test for g9_afscope.c: a failed removal queue keeps the open state for retry. */
#include <stdio.h>
#include <string.h>
#include "../src/g9_afscope.c"

static int ui_fail;
u8 p_peek8(u32 a) { (void)a; return 0; }
u16 p_peek16(u32 a) { if (a == S_MFA_MAG) return 300; return 0; }
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
void *p_memcpy(void *d, const void *s, u32 n) { return memcpy(d, s, n); }
void p_poke8(u32 a, u8 v) { (void)a; (void)v; }
int p_ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3)
{
    if (ui_fail) return -1;
    u32 (*f)(u32, u32, u32, u32) = (u32 (*)(u32, u32, u32, u32))(fn & ~1u);
    f(a0, a1, a2, a3);
    return 1;
}

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    ok_fw = 1; cfg.enable = 1; opened = 1; mag_saved = 300;
    ui_fail = 1;
    int r1 = g9_afscope_remove();
    CHECK(r1 < 0 && cfg.enable == 0 && opened == 1 && mag_saved == 300, "failed UI queue reports failure and keeps the open view state for retry");
    ui_fail = 0;
    int r2 = g9_afscope_remove();
    CHECK(r2 == 0 && opened == 0 && mag_saved == -1, "retry queues removal, succeeds, and clears the saved state");
    if (!fails) printf("PASS g9afscope\n");
    return fails ? 1 : 0;
}
