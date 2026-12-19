/* Host test for menu.c driven through the PC simulator sources: Live LUT group navigation with LEFT/RIGHT and the
 * film detail curve/chart refreshing after a Fine-tune change. Needs out/NOVALUTS.BIN in the working directory. */
#define main sim_main_unused
#include "../../host/sim.c"
#undef main

/* screen ids of menu.c (private enum there) */
enum { M_HOME, M_PAGE, M_SHELF, M_DETAIL, M_LUT, M_APP };
static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)

static void step_ms(int ms) { while (ms > 0) { now_ms += 33; menu_tick(now_ms); frame(); ms -= 33; } }
static void dummy_ret(int closed) { (void)closed; }

int main(void)
{
    fwmem[0x428] = 0x02; fwmem[0x429] = 0x01;
    g_init(bb); feat_init(); pages_init(); can_lease(1); menu_open();

    /* Live LUT: RIGHT jumps to the next group, LEFT to the previous group (same rule, other way) */
    menu_key(K_RIGHT, K_RIGHT); menu_key(K_MENU, K_MENU);
    CHECK((menu_test_screen() & 0xff) == M_LUT, "Live LUT screen opens from the home tile");
    int a1 = menu_test_select("PACK ALPHA");
    int a2 = menu_test_select("PACK ALPHA 2");
    int b1 = menu_test_select("PACK BETA");
    int b2 = menu_test_select("PACK BETA 2");
    CHECK(a1 >= 0 && a2 == a1 + 1 && b1 > a2 && b2 == b1 + 1, "synthetic pack groups are listed");
    menu_test_select("PACK ALPHA 2");
    menu_key(K_RIGHT, K_RIGHT);
    CHECK(menu_test_sel() == b1, "RIGHT from a LUT jumps to the first LUT of the next group");
    menu_test_select("PACK BETA 2");
    menu_key(K_LEFT, K_LEFT);
    CHECK(menu_test_sel() == a1, "LEFT from a LUT jumps to the first LUT of the previous group");
    menu_test_select("PACK BETA");
    menu_key(K_LEFT, K_LEFT);
    CHECK(menu_test_sel() == a1, "LEFT from a group's first LUT reaches the previous group's first LUT");
    menu_test_select("PACK ALPHA 2");
    menu_key(K_LEFT, K_LEFT);
    { int s = menu_test_sel(); CHECK(s >= 0 && s < a1, "LEFT from the first group's second LUT reaches the rows above it"); }
    menu_test_select("PACK ALPHA");
    menu_key(K_LEFT, K_LEFT);
    { int s = menu_test_sel(); CHECK(s >= 0 && s < a1, "LEFT from the first LUT group reaches the rows above it"); }

    /* film detail: a Fine-tune change must refresh the curve and the colour chart on return */
    menu_delegate(0, 0, dummy_ret);
    CHECK((menu_test_screen() & 0xff) == M_SHELF, "film shelf opens");
    CHECK(menu_test_select("Portrait 400") >= 0, "Portrait 400 is on the shelf");
    menu_key(K_MENU, K_MENU);                    /* load the film so Strength applies to it */
    step_ms(1300);                               /* shelf_load settles (1150 ms) */
    menu_key(K_PLAY, K_PLAY);                    /* open the film detail */
    CHECK((menu_test_screen() & 0xff) == M_DETAIL, "film detail opens");
    step_ms(800);                                /* the table is read 220 ms after the film settles */
    u32 p0 = menu_test_patch(0);
    int y0 = menu_test_curve_y(200);
    CHECK(y0 > 0 && y0 < 64, "detail curve is drawn after the table load");
    menu_key(K_DOWN, K_DOWN);                    /* keyboard focus on Fine-tune */
    menu_key(K_MENU, K_MENU);
    CHECK((menu_test_screen() & 0xff) == M_PAGE, "Fine-tune opens from the detail screen");
    cfg.t_mid = 30; cfg.look_strength = 40; feat_apply_look();
    menu_key(K_FN2, K_FN2);                      /* back to the film detail */
    CHECK((menu_test_screen() & 0xff) == M_DETAIL, "back on the film detail");
    step_ms(800);
    CHECK(menu_test_curve_y(200) != y0, "detail curve refreshes after a Fine-tune change");
    CHECK(menu_test_patch(0) != p0, "detail colour chart refreshes after a Strength change");
    int y1 = menu_test_curve_y(200);
    menu_key(K_DOWN, K_DOWN);                    /* keyboard focus back on Fine-tune */
    menu_key(K_MENU, K_MENU);
    CHECK((menu_test_screen() & 0xff) == M_PAGE, "Fine-tune opens again");
    cfg.t_mid = 60; feat_apply_look();           /* tone only: Strength and the table stay the same */
    menu_key(K_FN2, K_FN2);
    step_ms(800);
    CHECK(menu_test_curve_y(200) != y1, "detail curve refreshes after a tone-only change");

    /* look_get: index 0 and out-of-range indices must return a safe in-bounds look, never looks[-1] */
    CHECK(look_count() > 0 && look_get(1) == &looks[0] && look_get(0) == &looks[0] &&
          look_get(-4) == &looks[0] && look_get(look_count() + 1) == &looks[0],
          "look_get guards index 0 and out-of-range indices");

    if (!fails) printf("PASS menu\n");
    return fails ? 1 : 0;
}
