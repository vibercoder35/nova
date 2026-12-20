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

    /* look library side preview: a non-active LUT film must show its film curve, not Standard */
    {
        int n, nc = -1;
        for (int i = 1; i <= look_count(); i++) if (!strcmp(look_get(i)->name, "Portrait 400 NC")) nc = i;
        CHECK(nc > 0 && nc != cfg.look, "Portrait 400 NC is a non-active film look");
        const page *const *tabs = menu_pages(&n);
        CHECK(n >= 1, "pages are available");
        menu_delegate(2, tabs[0], dummy_ret);             /* Looks page */
        CHECK(menu_test_select("Look") >= 0, "Looks page has the Look submenu");
        menu_key(K_MENU, K_MENU);                          /* Look library */
        CHECK(menu_test_select("Film colour") >= 0, "Look library lists Film colour");
        menu_key(K_MENU, K_MENU);                          /* film colour group page */
        CHECK(menu_test_select("Portrait 400 NC") >= 0, "Portrait 400 NC is in Film colour");
        cfg.t_mid = 0; cfg.look_strength = 40; feat_apply_look();   /* active Strength below 100: preview must still use full strength */
        step_ms(800);                                      /* table read 220 ms after the row settles */
        frame();
        int std_y = pages_test_curve(88, 0), preview_y = pages_test_curve(88, 1);
        CHECK(std_y > 0 && preview_y > 0, "side panel curves are drawn");
        CHECK(preview_y != std_y, "non-active LUT film preview curve differs from Standard");
        int py[15], k = 0, ndiff = 0;
        for (int i = 20; i < 170; i += 10) { py[k++] = pages_test_curve(i, 1); ndiff += pages_test_curve(i, 1) != pages_test_curve(i, 0); }
        CHECK(ndiff >= 8, "non-active LUT film preview curve differs from Standard across the curve");
        int active_look = cfg.look;
        cfg.look = nc; cfg.film_var = 0; cfg.t_mid = 0; cfg.look_strength = 40; feat_apply_look();
        step_ms(100); frame();
        k = 0; int low_diff = 0;
        for (int i = 20; i < 170; i += 10) if (pages_test_curve(i, 1) != py[k++]) low_diff++;
        CHECK(low_diff > 0, "non-active LUT film preview uses full strength while active Strength is lower");
        cfg.look_strength = 100; feat_apply_look();
        step_ms(100); frame();
        int active_y = pages_test_curve(88, 1);
        CHECK(active_y == preview_y, "non-active LUT film preview curve matches the active film curve");
        k = 0; int eq = 1;
        for (int i = 20; i < 170; i += 10) if (pages_test_curve(i, 1) != py[k++]) eq = 0;
        CHECK(eq, "non-active LUT film preview matches the film curve at full strength across the curve");
        cfg.look = active_look; cfg.t_mid = 0; cfg.look_strength = 100; feat_apply_look();
    }

    /* an unreadable LUT must fail before any V-Log base rows are installed; the loaded film stays active */
    {
        int film_look = cfg.look;
        CHECK(film_look > 0, "a film is loaded before the failed LUT selection");
        FILE *bad = fopen("out/NOVALUTS.BIN", "wb");
        if (bad) fclose(bad);                    /* empty pack: fseek succeeds past EOF, fread fails */
        feat_lut_select(5);
        CHECK(cfg.lut == 0 && cfg.look == film_look, "unreadable LUT clears cfg.lut and keeps the loaded film");
        static u8 tab[2187];
        CHECK(feat_hw_table(tab) == 1, "film table remains active after the failed LUT selection");
    }

    /* look_get: index 0 and out-of-range indices must return a safe in-bounds look, never looks[-1] */
    CHECK(look_count() > 0 && look_get(1) == &looks[0] && look_get(0) == &looks[0] &&
          look_get(-4) == &looks[0] && look_get(look_count() + 1) == &looks[0],
          "look_get guards index 0 and out-of-range indices");

    if (!fails) printf("PASS menu\n");
    return fails ? 1 : 0;
}
