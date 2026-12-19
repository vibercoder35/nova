/* Host test for opengate.c: fh_ok validation and restore ownership on foreign patch changes. */
#include <stdio.h>
#include <string.h>
#include "../src/opengate.c"

struct slot { u32 a; u8 b[4]; };
static struct slot S[64]; static int ns;
static struct slot *slot(u32 a) { for (int i = 0; i < ns; i++) if (a >= S[i].a && a < S[i].a + 4u) return &S[i]; return 0; }
static void add_slot(u32 a) { if (ns < 64) { S[ns].a = a; memset(S[ns].b, 0, 4); ns++; } }
u8 p_peek8(u32 a) { struct slot *s = slot(a); return s ? s->b[a - s->a] : 0; }
u16 p_peek16(u32 a) { return (u16)(p_peek8(a) | (u16)p_peek8(a + 1u) << 8); }
u32 p_peek32(u32 a) { return (u32)p_peek16(a) | (u32)p_peek16(a + 2u) << 16; }
void p_poke8(u32 a, u8 v) { (void)a; (void)v; }
void p_poke16(u32 a, u16 v) { (void)a; (void)v; }
void p_poke32(u32 a, u32 v) { (void)a; (void)v; }
void p_code_patch(u32 a, const u8 *b, u32 n)
{
    struct slot *s = slot(a);
    if (s) for (u32 k = 0; k < n && k < 4; k++) s->b[k] = b[k];
}
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
int p_recording(void) { return 0; }
int c24_fw_raw(int on, int exact24) { (void)on; (void)exact24; return 0; }
int c24_state_get(void) { return 0; }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
static void seed_orig(void)
{
    for (u32 i = 0; i < NA(GC); i++) { add_slot(GC[i].addr); memcpy(slot(GC[i].addr)->b, GC[i].orig, GC[i].n); }
    for (u32 i = 0; i < NA(G23); i++) { add_slot(G23[i].addr); memcpy(slot(G23[i].addr)->b, G23[i].orig, G23[i].n); }
    for (u32 i = 0; i < 6; i++) { add_slot(FH_ADDR[i]); memcpy(slot(FH_ADDR[i])->b, FH_ORIG[i], 4); }
}
int main(void)
{
    seed_orig();
    CHECK(fh_ok() == 1, "default sensor window is valid");
    og_fh_n = 0; CHECK(fh_ok() == 0, "zero sensor window count is refused");
    og_fh_n = 0xdce; og_fh_end = 0x10000; CHECK(fh_ok() == 0, "window end past 16 bits is refused");
    og_fh_end = 0xde3; og_win_w = 4129; CHECK(fh_ok() == 0, "odd window width is refused");
    og_win_w = 4128; CHECK(fh_ok() == 1, "restored defaults are valid again");

    /* simulate an applied open gate: GC sites hold NOVA's values, two FH sites are written */
    for (u32 i = 0; i < NA(GC); i++) memcpy(slot(GC[i].addr)->b, GC[i].val, GC[i].n);
    memcpy(slot(GC[2].addr)->b, "\xAA\xBB\xCC\xDD", 4);       /* foreign overwrite before restore */
    applied = 1; kind = 6;
    fh_write();
    int owned = 0, victim = -1; u8 was_owned[6] = {0};
    for (int i = 0; i < 6; i++) { was_owned[i] = (u8)fh_ours[i]; if (fh_ours[i]) { owned++; if (victim < 0) victim = i; } }
    CHECK(owned > 0, "fh_write records ownership of sensor/window patches");
    if (victim >= 0) slot(FH_ADDR[victim])->b[0] ^= 0x5a;       /* foreign overwrite of one owned FH site */

    restore_all();
    CHECK(applied == 0 && kind == 0, "restore_all clears the open-gate state");
    CHECK(slot(GC[0].addr)->b[0] == GC[0].orig[0] && slot(GC[1].addr)->b[0] == GC[1].orig[0],
          "restore_all restores owned GC sites");
    CHECK(slot(GC[2].addr)->b[0] == 0xAA && slot(GC[2].addr)->b[1] == 0xBB,
          "restore_all leaves a foreign GC site untouched");
    if (victim >= 0) {
        CHECK(slot(FH_ADDR[victim])->b[0] == (u8)(fh_mine[victim][0] ^ 0x5a),
              "restore_all leaves a foreign FH site untouched");
        int restored_other = 0;
        for (int i = 0; i < 6; i++) if (i != victim && was_owned[i]) {
            CHECK(memcmp(slot(FH_ADDR[i])->b, FH_ORIG[i], 4) == 0, "restore_all restores another owned FH site");
            restored_other = 1;
        }
        if (owned > 1) CHECK(restored_other, "restore test exercised a second owned FH site");
    }
    if (!fails) printf("PASS opengate\n");
    return fails ? 1 : 0;
}
