/* Host tests for expo.c: MP4 PANA box bounds, chunked long-clip repair, and menu-open deferral. */
#include <stdio.h>
#include <string.h>
#include "plat.h"
#include "../src/expo.c"

static u8 g_file[4096]; static u32 g_len, g_pos, g_rwpos, g_scratch_len, g_tick;
static int g_ropen, g_rwopen, g_io_opens, g_io_writes, g_dcf_calls, g_rec_call;
static u8 g_scratch[64];
char nova_scratch[6144];

int p_fopen(const char *path) { (void)path; g_pos = 0; g_ropen = 1; return 0; }
int p_fseek(u32 off) { if (!g_ropen || off > g_len) return -1; g_pos = off; return 0; }
int p_fread(void *dst, u32 len) { if (!g_ropen || len > g_len - g_pos) return -1; memcpy(dst, g_file + g_pos, len); g_pos += len; return (int)len; }
void p_fclose(void) { g_ropen = 0; }
int p_fsize(void) { return g_ropen ? (int)g_len : -1; }
void *p_scratch(u32 *len) { *len = g_scratch_len; return g_scratch; }
u32 p_ticks(void) { return g_tick; }
int p_recording(void) { return g_rec_call == 0 ? 1 : 0; }
int p_plain_shooting(void) { return 1; }
u8 p_peek8(u32 a) { static const char suf[] = "_PANA"; if (a >= 0x00052f20u && a < 0x00052f20u + 5u) return (u8)suf[a - 0x00052f20u]; return 0; }
int g9cs_scratch_busy(void) { return 0; }
int og_is24c(void) { return 0; }
int og_is24c23(void) { return 0; }
u32 g9r_last_shot_id(void) { return 0x00010001u; }
int g9_rating_dcf_path(char *dst, u32 cap, int folder, const char *suffix5, int file, const char *ext)
{ (void)dst; (void)cap; (void)folder; (void)suffix5; (void)file; (void)ext; g_dcf_calls++; return -1; }
int g9r_io_open_rw(const char *path) { (void)path; g_io_opens++; g_rwopen = 1; g_rwpos = 0; return 0; }
int g9r_io_seek(u32 off) { if (!g_rwopen || off > (u32)sizeof g_file) return -1; g_rwpos = off; return 0; }
int g9r_io_write(const void *src, u32 len) { if (!g_rwopen || g_rwpos + len > sizeof g_file) return -1; memcpy(g_file + g_rwpos, src, len); g_rwpos += len; if (g_rwpos > g_len) g_len = g_rwpos; g_io_writes++; return (int)len; }
void g9r_io_close(void) { g_rwopen = 0; }
void *p_memset(void *d, int c, u32 n) { return memset(d, c, n); }
void *p_memcpy(void *d, const void *s, u32 n) { return memcpy(d, s, n); }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)

static void put32(u32 off, u32 v) { g_file[off] = (u8)(v >> 24); g_file[off + 1] = (u8)(v >> 16); g_file[off + 2] = (u8)(v >> 8); g_file[off + 3] = (u8)v; }
static void puttype(u32 off, const char *t) { memcpy(g_file + off, t, 4); }
static void box(u32 off, u32 size, const char *type) { put32(off, size); puttype(off + 4, type); }
static u32 build_valid_pana(void)
{
    memset(g_file, 0, sizeof g_file); g_len = 56;
    box(0, 8, "ftyp");
    box(8, 48, "moov");
    box(16, 40, "udta");
    box(24, 32, "PANA");
    g_file[32] = 0x48;
    g_file[36] = 3; g_file[37] = 'Q'; g_file[38] = '2'; g_file[39] = '3';
    g_file[40] = 0x1e; g_file[41] = 0; g_file[42] = 0; g_file[43] = 0; g_file[44] = 0x32; g_file[45] = 0x22;
    return 45;
}
static u32 build_up(void)
{
    memset(g_file, 0, sizeof g_file); g_len = 200;
    box(0, 8, "ftyp");
    box(8, 96, "moov");                 /* declared end 104 */
    box(16, 88, "trak");
    box(24, 80, "mdia");
    box(32, 72, "minf");
    box(40, 32, "stbl");                /* declared end 72 (undercounts by n=16) */
    box(48, 8, "free");
    /* 56..71: 16 stray bytes (zeros) */
    box(72, 8, "stts");
    box(80, 8, "stsc");
    box(88, 32, "udta");                /* real mmoov end 120 = M_end + n */
    for (u32 i = 96; i < 120; i++) g_file[i] = (u8)(0xA0u + (i - 96));
    box(120, 8, "free");                /* top-level free box after the real moov end */
    for (u32 i = 128; i < 200; i++) g_file[i] = (u8)i;
    return 72;
}

static void test_rate_box(void)
{
    u32 at = build_valid_pana();
    int val = 0; g_ropen = 0; g_pos = 0;
    CHECK(p_fopen("a:\\x.MP4") == 0, "open valid mock MP4");
    int r = find_rate_byte((u32 *)&val);
    CHECK(r == (int)at && val == 0x22 && pana_hdr == 0x48 && pana_at == 24,
          "find_rate_byte accepts a valid moov/udta/PANA chain");
    p_fclose();

    /* A udta box that claims to extend past moov (and past the file end) must not be followed into a PANA box. */
    memset(g_file, 0, sizeof g_file); g_len = 56;
    box(0, 8, "ftyp");
    box(8, 32, "moov");                 /* moov ends at 40 */
    box(16, 0x1000, "udta");            /* bogus: far beyond moov */
    box(24, 32, "PANA");                /* bytes exist in the file but outside the declared moov */
    g_file[32] = 0x48; g_file[36] = 3; g_file[37] = 'Q'; g_file[38] = '2'; g_file[39] = '3';
    g_file[40] = 0x1e; g_file[44] = 0x32; g_file[45] = 0x22;
    p_fopen("a:\\x.MP4"); val = 0; r = find_rate_byte((u32 *)&val); p_fclose();
    CHECK(r < 0, "find_rate_byte rejects a udta box that overruns its parent");

    /* A moov box that claims to extend past the file end is rejected before parsing children. */
    memset(g_file, 0, sizeof g_file); g_len = 56;
    box(0, 8, "ftyp"); box(8, 0x1000, "moov"); box(16, 40, "udta"); box(24, 32, "PANA");
    g_file[32] = 0x48; g_file[36] = 3; g_file[37] = 'Q'; g_file[38] = '2'; g_file[39] = '3';
    g_file[40] = 0x1e; g_file[44] = 0x32; g_file[45] = 0x22;
    p_fopen("a:\\x.MP4"); val = 0; r = find_rate_byte((u32 *)&val); p_fclose();
    CHECK(r < 0, "find_rate_byte rejects moov past file end");
}

static void test_long_fix(void)
{
    build_up();
    u8 before[200]; memcpy(before, g_file, sizeof before);
    g_scratch_len = 12;              /* much smaller than the 48-byte move: forces several chunks */
    strcpy(c24_fix_path, "a:\\x.MP4");
    g_io_opens = g_io_writes = 0;
    int r = fix_fhd();
    CHECK(r == 1 && fhd_fix_dbg[0] == 16, "fix_fhd repairs a long clip with a small scratch buffer");
    int shifted = 1;
    for (u32 i = 0; i < 48; i++) if (g_file[56 + i] != before[72 + i]) shifted = 0;
    CHECK(shifted, "fix_fhd moves the complete 48-byte tail in chunks");
    CHECK(g_file[104] == 0 && g_file[105] == 0 && g_file[106] == 0 && g_file[107] == 24 &&
          memcmp(g_file + 108, "free", 4) == 0, "fix_fhd grows the top-level free box by n");
    CHECK(g_io_opens > 1 && g_io_writes > 1, "fix_fhd writes the tail in multiple chunks");
}

static void test_menu_defer(void)
{
    c24_fix_extra = 1;
    g_rec_call = 0; g_dcf_calls = 0; g_tick = 1000;
    c24_fix_poll(0);                 /* recording: remembers the end of the recording */
    g_rec_call = 1; g_tick = 1000;
    c24_fix_poll(0);                 /* not recording: pending repair is armed */
    g_tick = 5000;
    c24_fix_poll(1);                 /* menu open, after the settle timeout: must not touch the file */
    c24_fix_poll(1);
    CHECK(g_dcf_calls == 0, "c24_fix_poll does not touch card files while the NOVA menu is open");
    c24_fix_poll(0);                 /* menu closed: starts a fresh 2 s settle wait */
    CHECK(g_dcf_calls == 0, "c24_fix_poll waits for settle after the menu closes");
    g_tick = 7000;
    c24_fix_poll(0);
    CHECK(g_dcf_calls > 0, "c24_fix_poll resumes card work after the menu closes and settles");
    c24_fix_extra = 0;
}

int main(void)
{
    test_rate_box();
    test_long_fix();
    test_menu_defer();
    if (!fails) printf("PASS expo\n");
    return fails ? 1 : 0;
}
