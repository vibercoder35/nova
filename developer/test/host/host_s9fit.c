/* Host test for s9menu.c text layout, modal swipe and message persistence (audit 4).
 * Links the real F_S9L font from assets.c so line widths and glyph extents are measured for real. */
#include <stdio.h>
#include <string.h>
#include "../src/s9menu.c"

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)

/* ---------------------------------------------------------------- stub graphics: record pixels in a frame buffer */
static u32 fb[480][720];
static int cx0, cy0, cx1 = 720, cy1 = 480;

void g_getclip(int *x0, int *y0, int *x1, int *y1) { *x0 = cx0; *y0 = cy0; *x1 = cx1; *y1 = cy1; }
void g_clip(int x, int y, int w, int h) { cx0 = x; cy0 = y; cx1 = x + w; cy1 = y + h; }
u32 *g_row(int y) { return y >= 0 && y < 480 ? fb[y] : fb[0]; }
u32 g_mix(u32 dst, u32 c, u32 a) { (void)dst; if (a >= 255) return c & 0xffffffu; if (!a) return 0; u32 v = (((c >> 16) & 255u) * a + 127u) / 255u; return (v << 16) | (v << 8) | v; }
int g_rows(int *y0, int *y1) { *y0 = 0; *y1 = 480; return 1; }
static void fill(int x, int y, int w, int h, u32 c) {
    int a0 = x > cx0 ? x : cx0, a1 = x + w < cx1 ? x + w : cx1, b0 = y > cy0 ? y : cy0, b1 = y + h < cy1 ? y + h : cy1;
    for (int yy = b0; yy < b1; yy++) for (int xx = a0; xx < a1; xx++) fb[yy][xx] = c & 0xffffffu;
}
void g_fill(int x, int y, int w, int h, u32 c) { fill(x, y, w, h, c); }
void g_rframe(int x, int y, int w, int h, int r, int t, u32 c) { (void)r; (void)t; fill(x, y, w, h, c); }
void g_rrect(int x, int y, int w, int h, int r, u32 c) { (void)r; fill(x, y, w, h, c); }
void g_dim(int x, int y, int w, int h, int k) { (void)k; fill(x, y, w, h, 0); }
void g_line(int x0, int y0, int x1, int y1, int thick, u32 c) { (void)thick; (void)x0; (void)x1; (void)y0; (void)y1; (void)c; }
int g_isqrt(u32 v) { u32 r = 0; while ((r + 1) * (r + 1) <= v) r++; return (int)r; }
int g_sin(int a) { (void)a; return 0; } int g_cos(int a) { (void)a; return 4096; }
int g_text_w(const font *f, const char *s) { (void)f; return (int)strlen(s) * 8; }
int g_text(const font *f, int x, int y, const char *s, u32 c) { (void)f; (void)x; (void)y; (void)s; (void)c; return 0; }
void g_icon(const icon *set, int id, int x, int y, u32 c) { (void)set; (void)id; (void)x; (void)y; (void)c; }
u32 g_band_hash(void) { return 0; }
int g_textb_c(const font *f, int xc, int y, const char *s, u32 c, int track) { (void)f; (void)xc; (void)y; (void)s; (void)c; (void)track; return 0; }
int g_textb_cfit(const font *f, int xc, int y, const char *s, u32 c, int track, int maxw) { (void)f; (void)xc; (void)y; (void)s; (void)c; (void)track; (void)maxw; return 0; }
void g_textb_kern(const font *f, int x, int y, const char *s, u32 c, int track, const signed char *sub) { (void)f; (void)x; (void)y; (void)s; (void)c; (void)track; (void)sub; }
int g_textb_fit(const font *f, int x, int y, const char *s, u32 c, int track, int maxw) { (void)f; (void)x; (void)y; (void)s; (void)c; (void)track; (void)maxw; return 0; }
void g_band(u32 *buf, int y0, int h) { (void)buf; (void)y0; (void)h; }

/* ---------------------------------------------------------------- stub i18n / natmenu */
const char *tr(const char *en) { return en; }
const glyph *i18n_glyph(const font *f, unsigned cp, const u8 **blob) { (void)f; (void)cp; (void)blob; return 0; }
int i18n_lang(void) { return 1; }
u32 i18n_generation(void) { return 0; }
int nm_refresh(void) { return 0; }
int nm_find(u16 key) { (void)key; return -1; }
int nm_language(void) { return 1; }
int nm_native_app(void) { return 1; }
void nm_note(int op, int item, int value, int reason, u32 fwret, int extra) { (void)op; (void)item; (void)value; (void)reason; (void)fwret; (void)extra; }
int nm_last_reason(void) { return 0; }
int ui_hit_find(int x, int y, int slop, int *kind) { (void)x; (void)y; (void)slop; if (kind) *kind = 0; return -1; }
/* s9_touch and s9_open link in the cache / init / back paths: stubs for the tables and lookups they touch */
const nm_item nm_items[] = { {0} };
const nm_s9_row nm_s9_rows[] = { {0, 0, 0} };
const nm_s9_subtab nm_s9_subtabs[] = { {0, 0, 0} };
const nm_s9_tab nm_s9_tabs[] = { {0, 0, 0} };
const page *const *menu_pages(int *n) { *n = 0; return 0; }
int nm_s9_tab_count(void) { return 0; }
int nm_my_del(nm_mymenu *m, int pos) { (void)m; (void)pos; return 0; }
int nm_title(int item, char *buf, int max) { (void)item; if (max > 0) buf[0] = 0; return 0; }
int nm_available(int item, int which_page) { (void)item; (void)which_page; return 1; }
int nm_get(int item) { (void)item; return 0; }
const nm_value *nm_value_info(int item, u16 value) { (void)item; (void)value; return 0; }
int nm_close_native(void) { return 0; }
config cfg;
int n_luts; char lut_name[MAXLUT][20]; unsigned char lut_group[MAXLUT];
int look_count(void) { return 0; }
const look *look_get(int idx1) { (void)idx1; return 0; }
int fmt_int(char *d, int v) { char t[12]; int n = 0, k = 0; if (v < 0) { d[k++] = '-'; v = -v; } do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v); while (n) d[k++] = t[--n]; d[k] = 0; return k; }
char *s_cat(char *d, const char *s) { while (*s) *d++ = *s++; *d = 0; return d; }

/* ---------------------------------------------------------------- helpers */
static void clear_fb(void) { memset(fb, 0, sizeof fb); }
static int is_ink(u32 p) { return p != 0 && p != 0xecececu && p != 0xff000000u; }
static int is_frame(u32 p) { return p == 0xececec; }

static void put_msg(const char *s) { s_cpy(msg_buf, s, (int)sizeof msg_buf); msg_text = msg_buf; }

/* frame bounds of the drawn rectangle (C9_FRAME pixels) */
static void frame_bounds(int *x0, int *y0, int *x1, int *y1)
{
    *x0 = 9999; *y0 = 9999; *x1 = -1; *y1 = -1;
    for (int y = 0; y < 480; y++) for (int x = 0; x < 720; x++) if (is_frame(fb[y][x])) {
        if (x < *x0) *x0 = x; if (x > *x1) *x1 = x; if (y < *y0) *y0 = y; if (y > *y1) *y1 = y; }
}

static int ink_outside(int x0, int y0, int x1, int y1)
{
    int bad = 0;
    for (int y = 0; y < 480; y++) for (int x = 0; x < 720; x++)
        if (is_ink(fb[y][x]) && (x < x0 || x > x1 || y < y0 || y > y1)) bad++;
    return bad;
}

static int any_ink(void)
{
    for (int y = 0; y < 480; y++) for (int x = 0; x < 720; x++) if (is_ink(fb[y][x])) return 1;
    return 0;
}

/* wrap with the same rule as draw_help/draw_box and check every line fits maxw */
static int wrap_fits(const char *s, int maxw, int sx, int maxl, int *n_out, int *more_out)
{
    const char *st[24]; int ln[24]; int more = 0;
    int n = wrap_lines(s, maxw, sx, st, ln, maxl, &more);
    int ok = 1;
    for (int i = 0; i < n; i++) {
        char t[160]; int k = 0; for (; k < ln[i] && k < 159; k++) t[k] = st[i][k]; t[k] = 0;
        if (txt_raw(&F_S9L, 0, 0, t, 0, sx, sx, 0) > maxw) ok = 0;
    }
    if (!ok) printf("  wrap debug: n=%d more=%d maxw=%d sx=%d\n", n, more, maxw, sx);
    if (n_out) *n_out = n; if (more_out) *more_out = more;
    return ok;
}

static const char H_FILM_WB[] = "Apply each film's characteristic white balance shift (warmth / tint) before the LUT so Auto WB does not cancel it";
static const char H_GRAIN[] = "JPEG photos only (RAW untouched), through the camera's Rough Monochrome grain stage; type Lumix replaces its output by NOVA's Lumix grain. Try single shots first: long bursts may drop it; Exif may say Rough Monochrome";
static const char H_GRAIN_TYPE[] = "Lumix: Panasonic's Grain Effect computed by NOVA (fine, mid-tone grain, luma only), adds ~0.7-1.1 s per JPEG (estimate). Bursts and shots under 1.5 s apart get Rough instead. Not yet tried on the camera";
static const char H_TEXTURE[] = "Not film grain: less noise reduction, more detail, so the sensor's own noise shows (stronger at high ISO). Subtle on the LCD: judge it on the file";
/* the longest translated help in lang/es.txt (271 bytes): must not be cut and must fit the box */
static const char H_ES[] = "Solo fotos JPEG (RAW intactos), mediante la etapa de grano de Monocrom\u00e1tico rugoso de la c\u00e1mara; el tipo Lumix sustituye su salida por el grano Lumix de NOVA. Prueba primero con tomas sueltas: las r\u00e1fagas largas pueden perderlo; el Exif puede indicar Monocrom\u00e1tico rugoso";

static void check_help(const char *text, int row, int from_screen, const char *name)
{
    char msg[320]; s_cpy(msg, text, (int)sizeof msg);
    clear_fb(); ov = OV_HELP; ov_row = row; help_from_screen = from_screen; put_msg(msg);
    draw_help();
    int x0, y0, x1, y1; frame_bounds(&x0, &y0, &x1, &y1);
    CHECK(x0 == 258 && x1 == 703, name);
    CHECK(y0 >= 46 && y1 <= 477, name);
    CHECK(y1 - y0 + 1 >= 208, name);
    CHECK(ink_outside(x0, y0, x1, y1) == 0, name);
    CHECK(any_ink(), name);
}

int main(void)
{
    /* ---- wrapping rules used by draw_help */
    int n, more;
    CHECK(wrap_fits(H_FILM_WB, 422, 256, 16, &n, &more) && n > 4, "Film WB help needs the small-print path at full width");
    CHECK(wrap_fits(H_FILM_WB, 330, SX_SMALL, 13, &n, &more) && n <= 4 && !more, "Film WB help fits in small print");
    CHECK(wrap_fits(H_GRAIN, 330, SX_SMALL, 13, &n, &more) && !more && n >= 5, "Grain (photos) help fits in small print without cutting");
    CHECK(wrap_fits(H_GRAIN_TYPE, 330, SX_SMALL, 13, &n, &more) && !more, "Grain type help fits in small print without cutting");
    CHECK(wrap_fits(H_TEXTURE, 330, SX_SMALL, 13, &n, &more) && !more, "Texture help fits in small print without cutting");
    CHECK(wrap_fits(H_ES, 330, SX_SMALL, 13, &n, &more) && !more, "longest translated help (es) fits in small print without cutting");
    CHECK(wrap_fits(H_GRAIN, 422, 256, 16, &n, &more) && n > 4, "Grain (photos) help needs the small-print path at full width");

    /* ---- draw_help keeps every pixel inside the box */
    check_help(H_FILM_WB, -1, 0, "Film WB help box bounds");
    check_help(H_GRAIN, -1, 0, "Grain (photos) help box bounds");
    check_help(H_GRAIN, 0, 0, "Grain (photos) help box bounds on row 0");
    check_help(H_GRAIN, 7, 0, "Grain (photos) help box bounds on row 7");
    check_help(H_GRAIN_TYPE, -1, 0, "Grain type help box bounds");
    check_help(H_TEXTURE, -1, 0, "Texture help box bounds");
    check_help(H_ES, -1, 0, "translated Grain help box bounds");
    check_help(H_GRAIN, -1, 1, "help box bounds from a screen");
    {   /* more than 13 small-print lines: cut with an ellipsis, still inside the box */
        char big[320]; int k = 0; for (int i = 1; i <= 15; i++) { big[k++] = 'L'; big[k++] = (char)('0' + i / 10); big[k++] = (char)('0' + i % 10); big[k++] = '\n'; }
        big[k - 1] = 0;
        CHECK(wrap_fits(big, 330, SX_SMALL, 13, &n, &more) && n == 13 && more, "very long help is capped at 13 lines");
        check_help(big, -1, 0, "very long help box bounds (ellipsis)");
    }

    /* ---- draw_box keeps long confirmation / message text inside the box */
    for (int opt = 0; opt <= 1; opt++) {
        char big[320]; int k = 0;
        const char *w = "This confirmation message is long enough to need several lines in the box and must stay inside it. ";
        for (int i = 0; i < 2 && k < 300; i++) { const char *q = w; while (*q && k < 300) big[k++] = *q++; }
        big[k] = 0;
        clear_fb(); ov = OV_CONFIRM; ov_sel = 0; help_from_screen = 0; draw_box(big, opt);
        int bx0 = 138, bx1 = 581, by0 = opt ? 100 : 108, by1 = opt ? 371 : 367;
        CHECK(ink_outside(bx0, by0, bx1, by1) == 0, opt ? "long confirm box keeps text inside" : "long message box keeps text inside");
        CHECK(any_ink(), opt ? "long confirm box draws text" : "long message box draws text");
    }
    clear_fb(); ov = OV_CONFIRM; ov_sel = 0; draw_box("Delete 3 items?", 1);
    CHECK(ink_outside(138, 100, 581, 371) == 0, "short confirm box keeps text inside");

    /* ---- modal overlays: a right swipe must not call back() behind the modal */
    s9_guide = 1; now = 1000; s_open = 1; deleg = 0;
    static const int modals[] = { OV_CONFIRM, OV_MSG, OV_HELP, OV_NUM };
    for (unsigned i = 0; i < sizeof modals / sizeof modals[0]; i++) {
        ov = modals[i]; focus = F_LIST;
        s9_touch(60, 300, 1); s9_touch(200, 300, 3); s9_touch(300, 300, 2);
        CHECK(focus == F_LIST && ov == modals[i], "swipe right does not go back behind an open overlay");
    }
    ov = OV_NONE; focus = F_LIST;           /* outside the list area (left column): swipe right is back */
    s9_touch(60, 300, 1); s9_touch(200, 300, 3); s9_touch(300, 300, 2);
    CHECK(focus == F_SUB, "swipe right still goes back when no overlay is open");

    /* ---- messages survive the menu reopen after a failed hand-over */
    memset(tabs, 0, sizeof tabs); memset(subs, 0, sizeof subs); memset(rows, 0, sizeof rows);
    ntabs = 1; tabs[0].first = 0; tabs[0].count = 0; subs[0].count = 0; cur_tab = 0; cur_sub[0] = 0; focus = F_LIST; nvis = 0;
    s_open = 0; ssp = -1; ov = OV_MSG; put_msg("This function is not available (E23)"); now = 5000;
    s9_open();
    CHECK(s_open && ov == OV_MSG && msg_text == msg_buf && msg_buf[0] != 0, "s9_open keeps an open message");
    ov = OV_NONE; now = 6000; s9_open();
    CHECK(ov == OV_NONE, "s9_open starts with no overlay normally");
    s_open = 1; native_item = 0; native_seen = 0; native_t0 = 0; ov = OV_NONE; now = 2000;
    int r = s9_native_poll(2000);
    CHECK(r == 1 && native_item == -1 && ov == OV_MSG && msg_buf[0] != 0, "failed hand-over raises the message (E23)");
    now = 2100; s9_open();
    CHECK(ov == OV_MSG && msg_buf[0] != 0, "E23 message is still visible after fw.c's menu_open");

    /* ---- glyph_1x stops at the glyph box when the RLE overshoots (damaged pack) */
    clear_fb(); cx0 = 0; cy0 = 0; cx1 = 720; cy1 = 480;
    {
        glyph g = { 0, 0, 0, 4, 4, 0 };
        u8 blob[8] = { 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40, 0x40 };   /* 8 runs of 5 px = 40 > 4x4 */
        glyph_1x(&g, blob, 10, 20, RGB(222, 222, 222));
        int bad = 0; for (int y = 24; y < 60; y++) for (int x = 10; x < 60; x++) if (is_ink(fb[y][x])) bad++;
        CHECK(bad == 0, "glyph_1x does not paint below the glyph cell on an overshooting RLE");
    }

    if (!fails) printf("PASS s9fit\n");
    return fails ? 1 : 0;
}
