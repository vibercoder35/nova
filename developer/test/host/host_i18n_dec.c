/* host harness: i18n.c can_draw() must stop safely on malformed/truncated UTF-8. */
#include <stdio.h>
#include <string.h>
#include "i18n.h"
#include "feat.h"

static unsigned char *g_data; static long g_len, g_pos;
int p_fopen(const char *p) { (void)p; g_pos = 0; return g_data ? 0 : -1; }
int p_fread(void *d, u32 n) { (void)d; (void)n; return 0; }
int p_fseek(u32 off) { (void)off; return -1; }
void p_fclose(void) {}
u32 p_ticks(void) { return 0; }
config cfg;
int nm_language(void) { return 1; }
void feat_note(const char *m, u32 ms) { (void)m; (void)ms; }
static const glyph dg[8];
const font F_XS = { &dg[0] }, F_SM = { &dg[1] }, F_MD = { &dg[2] }, F_MDB = { &dg[3] };
const font F_LG = { &dg[4] }, F_ROW = { &dg[5] }, F_XL = { &dg[6] }, F_S9L = { &dg[7] };
#include "../src/i18n.c"

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    CHECK(can_draw("A\xc3\xa9") == 1, "can_draw accepts valid Latin-1 UTF-8");
    CHECK(can_draw("\xe2") == 0, "can_draw rejects truncated 3-byte lead at NUL");
    CHECK(can_draw("\xe2\x80") == 0, "can_draw rejects truncated 3-byte continuation");
    CHECK(can_draw("\xf0\x9f\x98") == 0, "can_draw rejects truncated 4-byte sequence");
    CHECK(can_draw("\xc3") == 0, "can_draw rejects truncated 2-byte lead");
    CHECK(can_draw("\xe2" "A") == 0, "can_draw rejects a non-continuation byte");
    if (!fails) printf("PASS i18n_dec\n");
    return fails ? 1 : 0;
}
