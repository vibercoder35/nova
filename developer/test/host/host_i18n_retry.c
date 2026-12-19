/* Host test: i18n.c retries a failed language load when the file appears later. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "i18n.h"
#include "feat.h"

static unsigned char *g_data; static long g_len, g_pos; static u32 g_ticks; static int notes;
int p_fopen(const char *p) { (void)p; g_pos = 0; return g_data ? 0 : -1; }
int p_fread(void *d, u32 n)
{
    if (!g_data || g_pos >= g_len) return 0;
    long k = g_len - g_pos; if ((long)n < k) k = (long)n;
    memcpy(d, g_data + g_pos, (size_t)k); g_pos += k; return (int)k;
}
int p_fseek(u32 off) { if ((long)off > g_len) return -1; g_pos = (long)off; return 0; }
void p_fclose(void) {}
u32 p_ticks(void) { return g_ticks; }

config cfg;
int nm_language(void) { return 1; }
void feat_note(const char *m, u32 ms) { (void)m; (void)ms; notes++; }
static const glyph dg[8];
const font F_XS = { &dg[0] }, F_SM = { &dg[1] }, F_MD = { &dg[2] }, F_MDB = { &dg[3] };
const font F_LG = { &dg[4] }, F_ROW = { &dg[5] }, F_XL = { &dg[6] }, F_S9L = { &dg[7] };

#include "../src/i18n.c"

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)

int main(int argc, char **argv)
{
    if (argc < 2) return 2;
    cfg.lang = 2; g_ticks = 0;
    i18n_init();                                  /* file missing: error, English stays, one note */
    CHECK(i18n_last_error < 0 && i18n_lang() == 1 && notes == 1, "missing language file falls back to English");
    FILE *f = fopen(argv[1], "rb"); if (!f) return 2;
    fseek(f, 0, SEEK_END); g_len = ftell(f); fseek(f, 0, SEEK_SET);
    g_data = (unsigned char *)malloc((size_t)g_len + 1); if (!g_data) return 2;
    if (g_len && fread(g_data, 1, (size_t)g_len, f) != (size_t)g_len) return 2;
    fclose(f);
    g_ticks = 500; i18n_tick();                   /* within the retry delay: still English */
    CHECK(i18n_lang() == 1 && notes == 1, "retry waits before reloading");
    g_ticks = 2500; i18n_tick();                  /* file now readable: load succeeds without another note */
    CHECK(i18n_last_error == 0 && i18n_lang() == 2 && strcmp(tr("Hello"), "Ciao") == 0 && notes == 1,
          "i18n_tick retries and loads the language when the file appears");
    if (!fails) printf("PASS i18n_retry\n");
    return fails ? 1 : 0;
}
