/* host test for gfx.c fit(): truncation checks the source byte, never unwritten buf[k], and keeps UTF-8 intact. */
#include <stdio.h>
#include <string.h>
#include "gfx.h"
#include "../src/gfx.c"

const unsigned char asset_blob[1] = {0};
const char *tr(const char *en) { return en; }
const glyph *i18n_glyph(const font *f, unsigned cp, const u8 **blob) { (void)f; (void)cp; (void)blob; return 0; }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    static const glyph gl[2] = {{0, 0, 0, 1, 1, 160}, {0, 0, 0, 1, 1, 160}};
    static const unsigned short cps[2] = {'A', 'B'};
    static const font f = {gl, cps, 2, 10, 8, 0, 0, 0, 0, 0};
    char b[128];
    const char *r = fit(&f, "AAAA", 0, 25, b, sizeof b);
    CHECK(r == b && strcmp(b, "A\xe2\x80\xa6") == 0, "fit truncates ASCII to the width and adds an ellipsis");
    r = fit(&f, "A\xc3\xa9" "AA", 0, 25, b, sizeof b);
    CHECK(r == b && strcmp(b, "A\xe2\x80\xa6") == 0, "fit never splits a UTF-8 sequence at the cut point");
    char long_s[140]; memset(long_s, 'A', 130); long_s[130] = 0;
    r = fit(&f, long_s, 0, 0, b, sizeof b);
    CHECK(r == b && strcmp(b, "\xe2\x80\xa6") == 0, "fit with zero width returns only the ellipsis and stays in bounds");
    r = fit(&f, "AB", 0, 1000, b, sizeof b);
    CHECK(r == (const char *)"AB", "fit returns the original pointer when the string already fits");
    /* truncated UTF-8 at the end of a string must not make next_cp read past NUL */
    const char *u = "\xe2"; unsigned cp = next_cp(&u);
    CHECK(cp == 0xfffdu && *u == 0, "next_cp handles a truncated 3-byte lead at NUL");
    u = "\xe2\x80"; cp = next_cp(&u);
    CHECK(cp == 0xfffdu && *u == 0, "next_cp handles a truncated 3-byte sequence");
    u = "\xf0\x9f\x98"; cp = next_cp(&u);
    CHECK(cp == 0xfffdu && *u == 0, "next_cp handles a truncated 4-byte sequence");
    u = "\xc3"; cp = next_cp(&u);
    CHECK(cp == 0xfffdu && *u == 0, "next_cp handles a truncated 2-byte lead at NUL");
    u = "\xc3\xa9"; cp = next_cp(&u);
    CHECK(cp == 0xe9 && *u == 0, "next_cp still decodes valid 2-byte UTF-8");
    if (!fails) printf("PASS gfxfit\n");
    return fails ? 1 : 0;
}
