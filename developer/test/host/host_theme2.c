/* host tests for theme2.c blob validation and font-hook journal handling (T2_HOST build). */
#include <stdio.h>
#include <string.h>
#include "plat.h"
#define T2_HOST 1
#include "../src/theme2.c"

static u8 file_buf[8192]; static u32 file_len;
static u8 site_path[4] = {0x2d, 0xe9, 0xff, 0x4f};
static u8 site_meas[4] = {0x2d, 0xe9, 0xf0, 0x4f};
static u32 tab[2] = {0x11111111u, 0x22222222u};
static int writes, code_patches, fails, ui_call_fail;
static int ui_async, ui_wait_fail, ui_pending;
static u32 ui_req, ui_a0, ui_a1, ui_a2, ui_a3;

int p_file_read(const char *path, void *dst, u32 max)
{
    (void)path;
    u32 n = file_len < max ? file_len : max;
    memcpy(dst, file_buf, n);
    return (int)n;
}
int p_file_write(const char *p, const void *s, u32 n) { (void)p; (void)s; (void)n; return (int)n; }
int p_fopen(const char *p) { (void)p; return -1; }
int p_fread(void *d, u32 n) { (void)d; (void)n; return 0; }
void p_fclose(void) {}
int p_fseek(u32 o) { (void)o; return -1; }
int p_fsize(void) { return -1; }
int p_file_remove(const char *p) { (void)p; return 0; }
void *p_lease(u32 s) { (void)s; return 0; }
void p_unlease(void *p) { (void)p; }
u32 p_ticks(void) { return 0; }
int p_recording(void) { return 0; }
int p_cinelike(int on) { (void)on; return -1; }
int p_touch_enable(int on) { (void)on; return -1; }
void p_log(const char *s) { (void)s; }
void p_key_inject(u32 m) { (void)m; }
void p_block_flip(int on) { (void)on; }
int p_plain_shooting(void) { return 1; }
void p_state_text(int w, char *d) { (void)w; if (d) d[0] = 0; }
int p_battery_bars(void) { return 0; }
void *p_scratch(u32 *l) { if (l) *l = 0; return 0; }
int p_arena_free(void) { return 0; }
int p_ip_hook(int on) { (void)on; return -1; }
u32 p_ip_calls(void) { return 0; }
void *p_memcpy(void *d, const void *s, u32 n) { return memcpy(d, s, n); }
void *p_memset(void *d, int c, u32 n) { return memset(d, c, n); }

static u32 le32(const u8 *p) { return p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
static u32 core32(const void *p) { u32 v; memcpy(&v, p, 4); return v; }
u32 p_peek32(u32 a)
{
    if (a == ENTRY_PATH) return le32(site_path);
    if (a == ENTRY_MEASURE) return le32(site_meas);
    if (a == SET2_TAB) return tab[0];
    if (a == SET2_TAB + 4u) return tab[1];
    return 0;
}
u16 p_peek16(u32 a) { (void)a; return 0; }
u8 p_peek8(u32 a) { (void)a; return 0; }
void p_poke32(u32 a, u32 v) { (void)a; (void)v; }
void p_poke32_j(u32 a, u32 v)
{
    writes++;
    if (a == SET2_TAB) tab[0] = v;
    else if (a == SET2_TAB + 4u) tab[1] = v;
}
void p_poke16(u32 a, u16 v) { (void)a; (void)v; }
void p_poke8(u32 a, u8 v) { (void)a; (void)v; }
void p_code_patch(u32 a, const u8 *b, u32 n)
{
    code_patches++;
    if (a == ENTRY_PATH && n == 4) memcpy(site_path, b, 4);
    else if (a == ENTRY_MEASURE && n == 4) memcpy(site_meas, b, 4);
}
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
int p_ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3)
{
    if (ui_call_fail) return -1;
    if (ui_async) { ui_req = fn; ui_a0 = a0; ui_a1 = a1; ui_a2 = a2; ui_a3 = a3; ui_pending = 1; return 1; }
    ui_pending = 0;
    u32 (*f)(u32, u32, u32, u32) = (u32 (*)(u32, u32, u32, u32))(fn & ~1u);
    return (int)f(a0, a1, a2, a3), 1;
}
int ui_wait(int ticket, u32 timeout_ms, u32 *ret, void (*sleep_ms)(u32))
{
    (void)ticket; (void)timeout_ms; (void)sleep_ms;
    if (ui_wait_fail) return ui_wait_fail;
    if (ui_async && ui_pending) {
        ui_pending = 0;
        u32 (*f)(u32, u32, u32, u32) = (u32 (*)(u32, u32, u32, u32))(ui_req & ~1u);
        u32 r = f(ui_a0, ui_a1, ui_a2, ui_a3);
        if (ret) *ret = r;
        return 0;
    }
    if (ret) *ret = 0;
    return 0;
}

static u32 tcrc(const u8 *p, u32 n)
{
    u32 c = 0xffffffffu;
    while (n--) { c ^= *p++; for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xedb88320u & (0u - (c & 1u))); }
    return ~c;
}
static void put32(u8 *p, u32 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); p[2] = (u8)(v >> 16); p[3] = (u8)(v >> 24); }
static void put16(u8 *p, u16 v) { p[0] = (u8)v; p[1] = (u8)(v >> 8); }
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)

static int blob_ok(u8 *b, u32 len) { file_len = len; memcpy(file_buf, b, len); pool_used = 0; writes = 0; return apply_blob(T2_UI_PATH); }
/* minimal valid DCWF: 1 glyph ('A'), two styles, ns=2, nc=2 */
static u32 make_dcw(u8 *b, u16 lo, u16 hi, u32 table0, u32 glyph_off)
{
    memset(b, 0, 0x40);
    put32(b, 0x46574344u); put16(b + 4, 1);
    put16(b + 0x0c, lo); put16(b + 0x0e, hi); put16(b + 0x10, 2); put16(b + 0x12, 2);
    put32(b + 0x14, table0); put32(b + 0x18, 0x28); put32(b + 0x1c, 0x3e);
    put32(b + 0x20, glyph_off); put32(b + 0x28, glyph_off);
    put16(b + 0x30, 160); put16(b + 0x32, 2); put16(b + 0x34, 2);
    b[0x38] = 1; b[0x39] = 2;
    return 0x3e;
}
static int dcw_apply(u8 *b, u32 len)
{
    file_len = len; memcpy(file_buf, b, len); pool_used = 0; writes = 0; code_patches = 0; nj = 0; g_font_state = 0; g_dcw = 0;
    ui_async = 0; ui_wait_fail = 0; ui_pending = 0;
    memcpy(site_path, "\x2d\xe9\xff\x4f", 4); memcpy(site_meas, "\x2d\xe9\xf0\x4f", 4);
    return apply_font();
}
static void make_valid(u8 *b, u32 *plen, u32 o4, u32 o8)
{
    memset(b, 0, 64);
    put32(b, GXTH); put32(b + 4, 1); put32(b + 8, 1); put32(b + 12, 1); put32(b + 16, 8);
    put32(b + 24 + 0, 2); put32(b + 24 + 2, 0);       /* set 2, code 0 (u16 writes via put32 are little endian: low half = set/code) */
    b[24] = 2; b[25] = 0; b[26] = 0; b[27] = 0;
    put32(b + 24 + 4, o4); put32(b + 24 + 8, o8);
    put32(b + 24 + 12, 0x11111111u); put32(b + 24 + 16, 0x22222222u);
    put32(b + 48, 0);                                 /* relocation offset 0 in data */
    put32(b + 52, 0); put32(b + 56, 0);               /* data 8 bytes */
    put32(b + 20, tcrc(b + 52, 8));
    *plen = 60;
}

int main(void)
{
    u8 b[256]; u32 len;
    /* malformed headers must be rejected without any firmware write */
    memset(b, 0, sizeof b); put32(b, GXTH); put32(b + 4, 1); put32(b + 8, 0xffffffffu); put32(b + 12, 0); put32(b + 16, 0);
    CHECK(blob_ok(b, 24) == -2 && writes == 0 && pool_used == 0, "theme2 huge ne rejected without writes");
    memset(b, 0, sizeof b); put32(b, GXTH); put32(b + 4, 1); put32(b + 8, 0); put32(b + 12, 0x40000000u); put32(b + 16, 0);
    CHECK(blob_ok(b, 24) == -2 && writes == 0, "theme2 huge nr rejected without writes");
    memset(b, 0, sizeof b); put32(b, GXTH); put32(b + 4, 1); put32(b + 8, 1); put32(b + 12, 0); put32(b + 16, 0);
    CHECK(blob_ok(b, 24) == -2 && writes == 0, "theme2 header/data length mismatch rejected");
    make_valid(b, &len, 4, 4); put32(b + 48, 0xffffffffu); put32(b + 20, tcrc(b + 52, 8));
    CHECK(blob_ok(b, len) == -2 && writes == 0, "theme2 reloc offset wrap rejected");
    make_valid(b, &len, 4, 4); put32(b + 48, 8);
    CHECK(blob_ok(b, len) == -2 && writes == 0, "theme2 reloc at end of data rejected");
    make_valid(b, &len, 0xfffffff8u, 4);
    CHECK(blob_ok(b, len) == -2 && writes == 0, "theme2 entry start offset wrap rejected");
    make_valid(b, &len, 4, 0xfffffff0u);
    CHECK(blob_ok(b, len) == -2 && writes == 0, "theme2 entry end offset wrap rejected");
    make_valid(b, &len, 4, 9);
    CHECK(blob_ok(b, len) == -2 && writes == 0, "theme2 entry end past data rejected");
    make_valid(b, &len, 4, 4); b[24] = 2; b[25] = 0; b[26] = (u8)(SET2_N & 0xff); b[27] = (u8)(SET2_N >> 8);
    CHECK(blob_ok(b, len) == -2 && writes == 0, "theme2 entry code out of range rejected");
    make_valid(b, &len, 4, 4); b[24] = 7; b[25] = 0;
    CHECK(blob_ok(b, len) == -2 && writes == 0, "theme2 unknown image set rejected");
    make_valid(b, &len, 4, 4); put32(b + 24 + 12, 0xdeadbeefu);
    CHECK(blob_ok(b, len) == -1 && writes == 0 && pool_used == 0, "theme2 stock mismatch fails before any write");
    /* a valid blob still applies both table pointers */
    make_valid(b, &len, 4, 4); tab[0] = 0x11111111u; tab[1] = 0x22222222u;
    int r = blob_ok(b, len);
    u32 base = (u32)(pool + 52);                      /* data starts after header (24) + entry (24) + reloc (4) */
    CHECK(r == 0 && writes == 2 && tab[0] == base + 4 && tab[1] == base + 8, "theme2 valid blob re-points both table words");
    CHECK(pool_used >= 60, "theme2 valid blob reserves pool bytes");
    CHECK(le32(pool + 52) == base, "theme2 relocation adds the blob base to the data word");
    /* font blob: complete DCWF validation and font-hook state/removal */
    static u8 fb[0x40], bad[0x40]; u32 flen = make_dcw(fb, 'A', 'A', 0x20, 0x30);
    CHECK(dcw_ok(fb, flen) == 1, "theme2 valid minimal DCWF accepted");
    /* DCW measure/path arithmetic: huge glyph widths and 200 codes must not wrap 32-bit values */
    {
        u8 hb[0x40]; u16 codes[201]; u8 attr[16]; i32 w = 0, hh = 0; u32 yoff = 9, vscale = 0;
        u32 hlen = make_dcw(hb, 'A', 'A', 0x20, 0x30);
        memset(attr, 0, sizeof attr); attr[0] = 255; attr[1] = 255;
        put16(hb + 0x30, 0xffff); put16(hb + 0x32, 1); put16(hb + 0x34, 2);   /* width, ns=1, nc=2 */
        hb[0x38] = 1; put16(hb + 0x3a, 0x7fff); put16(hb + 0x3c, 0);         /* segment byte; x=32767, y=0 */
        for (u32 i = 0; i < 200; i++) codes[i] = 'A';
        codes[200] = 0;
        CHECK(dcw_ok(hb, hlen) == 1, "theme2 extreme-width DCWF is structurally valid");
        g_dcw = hb;
        CHECK(t2_dcw_measure(attr, codes, 200, &w, &hh) == 0 && w == 2673828 && hh == 255,
              "theme2 DCWF measure does not overflow u32 (200 x 0xffff glyph width)");
        CHECK(t2_dcw_path(attr, codes, &yoff, &vscale) != 0 && g_co[0] == 0x7fffffff && g_co[1] >= 0 &&
              yoff == 0 && vscale == F32_ONE, "theme2 DCWF path saturates the pen position instead of wrapping");
        g_dcw = 0;
    }
    memcpy(bad, fb, flen);
    bad[4] = 2; CHECK(!dcw_ok(bad, flen), "theme2 bad DCWF version rejected");
    memcpy(bad, fb, flen); put32(bad + 0x1c, flen - 1); CHECK(!dcw_ok(bad, flen), "theme2 DCWF declared length mismatch rejected");
    memcpy(bad, fb, flen); put16(bad + 0x0c, 'B'); CHECK(!dcw_ok(bad, flen), "theme2 DCWF reversed code range rejected");
    memcpy(bad, fb, flen); put16(bad + 0x0e, 0xffff); CHECK(!dcw_ok(bad, flen), "theme2 DCWF huge code range rejected");
    memcpy(bad, fb, flen); put32(bad + 0x14, 0xfffffff0u); CHECK(!dcw_ok(bad, flen), "theme2 DCWF style table offset wrap rejected");
    memcpy(bad, fb, flen); put32(bad + 0x20, flen); CHECK(!dcw_ok(bad, flen), "theme2 DCWF glyph offset past file rejected");
    memcpy(bad, fb, flen); put32(bad + 0x28, flen); CHECK(!dcw_ok(bad, flen), "theme2 DCWF second style table bad offset rejected");
    memcpy(bad, fb, flen); put32(bad + 0x20, 0x31); CHECK(!dcw_ok(bad, flen), "theme2 DCWF odd glyph offset rejected");
    memcpy(bad, fb, flen); put16(bad + 0x32, 300); CHECK(!dcw_ok(bad, flen), "theme2 DCWF ns > segment buffer rejected");
    memcpy(bad, fb, flen); put16(bad + 0x34, 513); CHECK(!dcw_ok(bad, flen), "theme2 DCWF nc > coordinate buffer rejected");
    memcpy(bad, fb, flen); put16(bad + 0x32, 4); put32(bad + 0x1c, flen); CHECK(!dcw_ok(bad, flen), "theme2 DCWF glyph extent past file rejected");
    memcpy(bad, fb, flen); put16(bad + 0x32, 1); put16(bad + 0x34, 1); put32(bad + 0x1c, flen - 2); CHECK(!dcw_ok(bad, flen - 2), "theme2 DCWF odd nc extra word bound rejected");
    /* malformed blobs fail before queueing or patching */
    memcpy(bad, fb, flen); put32(bad + 0x20, flen);
    CHECK(dcw_apply(bad, flen) == -2 && g_font_state == 0 && code_patches == 0 && nj == 0 && pool_used == 0,
          "theme2 apply_font rejects bad DCWF without patch");
    memcpy(bad, fb, flen); put32(bad + 0x20, flen);
    font_install_ui((u32)bad, flen, 0, 0);
    CHECK(g_font_state == -1 && code_patches == 0 && nj == 0, "theme2 font_install_ui re-checks DCWF before patching");
    /* valid blob installs, then removal failure keeps hooks and journal entries */
    int fr = dcw_apply(fb, flen);
    CHECK(fr == 0 && g_font_state == 2 && nj == 2 && code_patches == 2 && g_dcw == pool, "theme2 valid DCWF installs both font hooks");
    CHECK(le32((const u8 *)site_path) != ORIG_PATH_W && le32((const u8 *)site_meas) != ORIG_MEAS_W, "theme2 font install changes both code words");
    cur_flags = T2_F_FONT; ui_call_fail = 1;
    restore_all();
    CHECK(g_font_state == 2 && nj == 2 && cur_flags == T2_F_FONT && pool_used > 0 && le32((const u8 *)site_path) != ORIG_PATH_W,
          "theme2 failed font removal keeps hooks, journal and pool");
    ui_call_fail = 0;
    restore_all();
    CHECK(g_font_state == 0 && nj == 0 && cur_flags == 0 && pool_used == 0 && le32((const u8 *)site_path) == ORIG_PATH_W
          && le32((const u8 *)site_meas) == ORIG_MEAS_W, "theme2 next removal restores both font hooks and clears state");
    /* asynchronous UI-task queue: install and removal must wait for the real job result */
    {
        ui_async = 0; ui_wait_fail = 0; ui_pending = 0;
        file_len = flen; memcpy(file_buf, fb, flen); pool_used = 0; writes = 0; code_patches = 0; nj = 0; g_font_state = 0; g_dcw = 0;
        memcpy(site_path, "\x2d\xe9\xff\x4f", 4); memcpy(site_meas, "\x2d\xe9\xf0\x4f", 4);
        ui_async = 1;
        CHECK(apply_font() == 0 && g_font_state == 2 && nj == 2 && code_patches == 2 && g_dcw == pool,
              "theme2 async queued install waits and succeeds");
        cur_flags = T2_F_FONT;
        restore_all();
        CHECK(g_font_state == 0 && nj == 0 && cur_flags == 0 && le32((const u8 *)site_path) == ORIG_PATH_W
              && le32((const u8 *)site_meas) == ORIG_MEAS_W, "theme2 async removal restores hooks and clears state");
    }
    {
        ui_async = 0; ui_wait_fail = 0; ui_pending = 0;
        file_len = flen; memcpy(file_buf, fb, flen); pool_used = 0; writes = 0; code_patches = 0; nj = T2_MAX_PATCH - 1; g_font_state = 0; g_dcw = 0;
        memcpy(site_path, "\x2d\xe9\xff\x4f", 4); memcpy(site_meas, "\x2d\xe9\xf0\x4f", 4);
        ui_async = 1;
        CHECK(apply_font() == -4 && g_font_state == -4 && code_patches == 0 && le32((const u8 *)site_path) == ORIG_PATH_W,
              "theme2 async queued install reports the UI job failure");
    }
    {
        int r = dcw_apply(fb, flen);
        CHECK(r == 0 && g_font_state == 2, "theme2 pre-timeout install ready");
        ui_async = 1; ui_wait_fail = -1; ui_pending = 0; cur_flags = T2_F_FONT;
        restore_all();
        CHECK(g_font_state == 2 && nj == 2 && cur_flags == T2_F_FONT && pool_used > 0 && le32((const u8 *)site_path) != ORIG_PATH_W,
              "theme2 removal timeout keeps font hooks journalled and pool reserved");
        ui_wait_fail = 0;
        restore_all();
        CHECK(g_font_state == 0 && nj == 0 && cur_flags == 0 && pool_used == 0
              && le32((const u8 *)site_path) == ORIG_PATH_W && le32((const u8 *)site_meas) == ORIG_MEAS_W,
              "theme2 removal after timeout restores hooks and clears journal");
    }
    if (!fails) printf("PASS theme2\n");
    return fails ? 1 : 0;
}
