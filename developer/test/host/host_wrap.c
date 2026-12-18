/* host test for pages.c wrap() and ui.c ui_wrap(): full lines must not write one byte past their buffers. */
#include <stdio.h>
#include <string.h>
#include "ui.h"
#include "i18n.h"
#include "menu.h"

/* stubs used by the wrapped functions */
const char *tr(const char *en) { return en; }
int g_text_w(const font *f, const char *s) { (void)f; (void)s; return 0; }
int g_text(const font *f, int x, int y, const char *s, u32 c) { (void)f; (void)x; (void)y; (void)s; (void)c; return 0; }
static char drawn[256];
static void grab(const char *s) { size_t n = strlen(s); if (n >= sizeof drawn) n = sizeof drawn - 1; memcpy(drawn, s, n); drawn[n] = 0; }
int g_textb_w(const font *f, const char *s, int track) { (void)f; (void)track; return (int)strlen(s) * 10; }
int g_textb(const font *f, int x, int y, const char *s, u32 c, int track) { (void)f; (void)x; (void)y; (void)c; (void)track; grab(s); return 0; }
int g_textb_fit(const font *f, int x, int y, const char *s, u32 c, int track, int maxw) { (void)f; (void)x; (void)y; (void)c; (void)track; (void)maxw; grab(s); return 0; }
int g_textb_cfit(const font *f, int xc, int y, const char *s, u32 c, int track, int maxw) { (void)f; (void)xc; (void)y; (void)c; (void)track; (void)maxw; grab(s); return 0; }
int g_textb_c(const font *f, int xc, int y, const char *s, u32 c, int track) { (void)f; (void)xc; (void)y; (void)c; (void)track; grab(s); return 0; }

#include "../src/pages.c"
#include "../src/ui.c"

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    static const glyph gl[1] = {{0, 0, 0, 1, 1, 160}};
    static const unsigned short cps[1] = {'A'};
    static const font f = {gl, cps, 1, 10, 8, 0, 0, 0, 0, 0};
    char a[63 + 1 + 1 + 1]; memset(a, 'A', 63); a[63] = ' '; a[64] = 'B'; a[65] = 0;
    int n = wrap(a, 0, 0, 10, 0xffffffffu);
    CHECK(n >= 1, "pages wrap handles a full 63-char line followed by another word");
    char b[95 + 1 + 1 + 1]; memset(b, 'A', 95); b[95] = ' '; b[96] = 'B'; b[97] = 0;
    int m = ui_wrap(&f, b, 0, 0, 10, 10, 0xffffffffu, 0, 2);
    CHECK(m >= 1, "ui_wrap handles a full 95-char line followed by another word");
    char c[10 + 1 + 100 + 1]; memset(c, 'A', 10); c[10] = ' '; memset(c + 11, 'B', 100); c[111] = 0;
    char want[96]; memset(want, 'A', 10); want[10] = ' '; memset(want + 11, 'B', 84); want[95] = 0;
    drawn[0] = 0;
    int q = ui_wrap(&f, c, 0, 0, 10, 10, 0xffffffffu, 0, 1);
    CHECK(q == 1 && strcmp(drawn, want) == 0, "ui_wrap last line copies all 95 chars without a stale byte");
    if (!fails) printf("PASS wrap\n");
    return fails ? 1 : 0;
}
