/* host harness: feeds a NOVALANG.BIN-like file to i18n.c's loader (i18n.c compiled separately with -DCUBE_HOST).
 * Prints: err <i18n_last_error>, tr <tr("Hello")>, glyph <adv16> <blob[0]> | glyph none. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "i18n.h"
#include "feat.h"

static unsigned char *g_data; static long g_len, g_pos;
int p_fopen(const char *p) { (void)p; g_pos = 0; return g_data ? 0 : -1; }
int p_fread(void *d, u32 n)
{
    if (!g_data || g_pos >= g_len) return 0;
    long k = g_len - g_pos; if ((long)n < k) k = (long)n;
    memcpy(d, g_data + g_pos, (size_t)k); g_pos += k; return (int)k;
}
int p_fseek(u32 off) { if ((long)off > g_len) return -1; g_pos = (long)off; return 0; }
void p_fclose(void) {}
u32 p_ticks(void) { return 0; }

config cfg;
int nm_language(void) { return 1; }
void feat_note(const char *m, u32 ms) { (void)m; (void)ms; }
static const glyph dg[8];
const font F_XS = { &dg[0] }, F_SM = { &dg[1] }, F_MD = { &dg[2] }, F_MDB = { &dg[3] };
const font F_LG = { &dg[4] }, F_ROW = { &dg[5] }, F_XL = { &dg[6] }, F_S9L = { &dg[7] };

extern int i18n_last_error;
extern volatile u32 i18n_stats[6];

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    FILE *f = fopen(argv[1], "rb"); if (!f) return 2;
    fseek(f, 0, SEEK_END); g_len = ftell(f); fseek(f, 0, SEEK_SET);
    g_data = (unsigned char *)malloc((size_t)g_len + 1); if (!g_data) return 2;
    if (g_len && fread(g_data, 1, (size_t)g_len, f) != (size_t)g_len) return 2;
    fclose(f);
    cfg.lang = 2;                                  /* LANGS[2] = Italiano, code "it" */
    i18n_init();
    printf("err %d\n", i18n_last_error);
    printf("tr %s\n", tr("Hello"));
    const u8 *blob = 0; const glyph *g = i18n_glyph(&F_XS, 0x10Du, &blob);
    if (g && blob) printf("glyph %d %d\n", (int)g->adv16, (int)blob[0]); else printf("glyph none\n");
    return 0;
}
