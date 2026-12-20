/* Host test for g9_night.c: stock table validation before snapshot/apply. */
#include <stdio.h>
#include <string.h>
#include "../src/g9_night.c"

static u32 tab[2 * MTX_WORDS], hw_sat = 0x40, hw_mtx[MTX_WORDS], act_out, mtx_state = 2, journaled;
u32 p_peek32(u32 a)
{
    for (u32 i = 0; i < sizeof checks / sizeof checks[0]; i++) if (checks[i].addr == a) return checks[i].val;
    if (a == MTX_STATE) return mtx_state;
    if (a == ACT_OUT) return act_out;
    if (a == HW_SAT) return hw_sat;
    if (a >= MTX_TABLE && a < MTX_TABLE + MTX_WORDS * 8u && ((a - MTX_TABLE) & 3u) == 0u) return tab[(a - MTX_TABLE) / 4u];
    if (a >= HW_MTX && a < HW_MTX + MTX_WORDS * 4u && ((a - HW_MTX) & 3u) == 0u) return hw_mtx[(a - HW_MTX) / 4u];
    return 0;
}
void p_poke32(u32 a, u32 v)
{
    if (a == MTX_STATE) mtx_state = v;
    else if (a == HW_SAT) hw_sat = v;
    else if (a >= MTX_TABLE && a < MTX_TABLE + MTX_WORDS * 8u && ((a - MTX_TABLE) & 3u) == 0u) tab[(a - MTX_TABLE) / 4u] = v;
    else if (a >= HW_MTX && a < HW_MTX + MTX_WORDS * 4u && ((a - HW_MTX) & 3u) == 0u) hw_mtx[(a - HW_MTX) / 4u] = v;
}
void p_poke32_j(u32 a, u32 v) { if (a >= MTX_TABLE && a < MTX_TABLE + MTX_WORDS * 8u) journaled++; p_poke32(a, v); }
u8 p_peek8(u32 a) { (void)a; return 0; }
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
void p_log(const char *s) { (void)s; }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
static void set_identity(void)
{
    for (u32 out = 0; out < 2; out++) for (u32 ch = 0; ch < 3; ch++) {
        u32 b = ch * 11u;
        tab[(b + 0u) * 2u + out] = 0;
        tab[(b + 1u) * 2u + out] = 0x44444444u; tab[(b + 2u) * 2u + out] = 0x44444444u;
        for (u32 i = 3; i < 11; i++) tab[(b + i) * 2u + out] = 0x00100010u;
    }
    hw_sat = 0x40; act_out = 0; mtx_state = 2; have_orig = 0; installed = 0; verified = 0; sat_forced = 0;
}
int main(void)
{
    g9_night_cfg c = G9_NIGHT_CFG_DEFAULT;
    set_identity();
    CHECK(g9_night_init() == 0, "g9_night_init accepts the stock identity table");
    journaled = 0;
    c.lcd_on = 1; c.evf_on = 1; c.lcd_level = 3; c.evf_level = 3; c.luma = 0;
    CHECK(g9_night_apply(&c) == 0 && installed == 1 && have_orig == 1, "g9_night_apply snapshots and installs on stock");
    CHECK(journaled >= 2 * MTX_WORDS, "g9_night_apply writes the table through the warm-restart journal");
    CHECK(orig_tab[0] == 0 && orig_tab[2u] == 0x44444444u && orig_tab[6u] == 0x00100010u, "snapshot holds the identity table");
    g9_night_remove();
    CHECK(installed == 0 && !have_orig && table_identity(), "g9_night_remove restores the identity table and clears the snapshot flag");

    /* table safety: a foreign word is never overwritten by an update or by restore */
    set_identity(); CHECK(g9_night_init() == 0, "re-init before ownership tests");
    CHECK(g9_night_apply(&c) == 0 && installed == 1, "apply for ownership tests");
    tab[6] ^= 0x11111111u;                           /* foreign change in the LCD R increments */
    { u32 bad = tab[6]; g9_night_cfg c2 = c; c2.lcd_level = 4;
      CHECK(g9_night_apply(&c2) < 0 && installed == 1 && tab[6] == bad,
            "g9_night_apply refuses to overwrite a foreign table change");
      g9_night_remove();
      CHECK(installed == 0 && !have_orig && tab[6] == bad && tab[0] == 0 && tab[1] == 0,
            "g9_night_remove restores only our own words and keeps the foreign word");
      CHECK(g9_night_apply(&c) < 0 && installed == 0 && have_orig == 0,
            "g9_night_apply revalidates the table after a partial restore");
    }

    /* stale red night table: must not be accepted or captured as the restore target */
    set_identity();
    tab[0] = 1; for (u32 i = 3; i < 11; i++) tab[i * 2u] = 0x000a000a;
    tab[11u * 2u] = 1; for (u32 i = 3; i < 11; i++) tab[(11u + i) * 2u] = 0;
    tab[22u * 2u] = 1; for (u32 i = 3; i < 11; i++) tab[(22u + i) * 2u] = 0;
    CHECK(g9_night_init() != 0, "g9_night_init rejects a stale night table");
    set_identity();
    CHECK(g9_night_init() == 0, "re-init on stock succeeds");
    tab[3] = 0;                                         /* table changes after init, before first apply */
    CHECK(g9_night_apply(&c) < 0 && installed == 0 && have_orig == 0, "g9_night_apply refuses to snapshot a non-identity table");
    if (!fails) printf("PASS g9night\n");
    return fails ? 1 : 0;
}
