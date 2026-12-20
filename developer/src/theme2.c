/* Native menu theme v2 ("S9 look") for GX80 firmware v1.2 — pass dayS9.  See theme2.h, map/native-theme2.md.
 * Freestanding (mod/build.sh flags: Thumb-2, soft-float, -mno-unaligned-access); uses only plat.h.
 * Rules kept: every write is checked against the stock value and journalled; code patches are single aligned 32-bit
 * words (each inside one 64-byte line) at addresses whose stock bytes are verified first; restore puts back only what
 * still holds our value. */
#include "theme2.h"
#ifndef T2_HOST
#include "gx80.h"                                  /* dly_tsk (port13 rewrites the SDK header) */
#endif
int ui_wait(int ticket, u32 timeout_ms, u32 *ret, void (*sleep_ms)(u32));   /* native.c */
static void t2_sleep(u32 ms)
{
#ifdef T2_HOST
    (void)ms;
#else
    dly_tsk(ms ? ms : 1);
#endif
}

/* ------------------------------------------------------------------ firmware addresses (v1.2) */
#define PAL_SRC      0x006b3fa8u   /* palette id 0 (303 x 0xAARRGGBB), descriptor 0x6b4464            CERTAIN */
#define PAL_N        303u
#define PAL_DESC     0x006b4464u
#define PAL_CUR      0x03c64e9cu   /* source pointer of the palette loaded in the renderer (0x964a02)   CERTAIN */
#define PAL_LIVE     0x03de4208u   /* 512 x R<<24|G<<16|B<<8|A (0x96434c)                               CERTAIN */
#define PAL_LIVE_PM  0x03de4a08u   /* 512 x premultiplied                                               CERTAIN */
#define SET2_TAB     0x00b3c6d4u
#define SET2_N       8471u
#define SET3_TAB     0x00b4affcu
#define SET3_N       0x3f1u
#define WTAB_LO      0x00b24218u   /* widget style table, 24-byte records, kind 0x6e terminates          CERTAIN */
#define WTAB_HI      0x00b260d8u
#define FW_REDRAW    0x002bd114u

/* ------------------------------------------------------------------ journal */
typedef struct { u32 addr, orig, mine; } jent;
static jent J[T2_MAX_PATCH];
static u8 J_code[(T2_MAX_PATCH + 7) / 8];
static void jset_code(u32 i, int code) { if (code) J_code[i >> 3] |= (u8)(1u << (i & 7)); else J_code[i >> 3] &= (u8)~(1u << (i & 7)); }
static int j_is_code(u32 i) { return (J_code[i >> 3] >> (i & 7)) & 1; }
static u32 nj, cur_flags;
static u8 pool[T2_POOL_BYTES] FAR __attribute__((aligned(16)));   /* build 2: in the FAR region (plat.h): valid in every mode, outside NOVA's image */
static u32 pool_used;

static int jpoke(u32 addr, u32 expect, u32 v)
{
    if (nj >= T2_MAX_PATCH) return -4;
    if (p_peek32(addr) != expect) return -1;
    J[nj].addr = addr; J[nj].orig = expect; J[nj].mine = v; jset_code(nj, 0); nj++;
    { extern void p_poke32_j(u32 a, u32 v); p_poke32_j(addr, v); }   /* b20: always journalled (theme tables in firmware RAM survive a warm restart) */
    return 0;
}
/* code word: single aligned 32-bit store through p_code_patch (cache maintenance); caller verified line placement */
static int jcode(u32 addr, u32 expect, u32 v)
{
    if (nj >= T2_MAX_PATCH) return -4;
    if ((addr & 3) || p_peek32(addr) != expect) return -1;
    J[nj].addr = addr; J[nj].orig = expect; J[nj].mine = v; jset_code(nj, 1); nj++;
    p_code_patch(addr, (const u8 *)&v, 4);
    return 0;
}

static int fw_ok(void)
{
    if (p_peek32(PAL_DESC + 4) != PAL_SRC || p_peek32(PAL_DESC + 8) != PAL_N) return 0;
    if (p_peek32(PAL_SRC + 4) != 0xff010101u || p_peek32(PAL_SRC + 8) != 0xffffffffu) return 0;
    if (p_peek32(WTAB_LO) != 9 || p_peek32(WTAB_HI) != 0x6e) return 0;       /* first kind 9, terminator 0x6e */
    return 1;
}

/* ================================================================== 1. palette */
typedef struct { u16 idx; u16 pad; u32 stock; u32 s9; } pal_ent;
static const pal_ent PAL_THEME[] = {
    { 131, 0, 0xffff00ffu, 0xffe8e8e8u },  /* NEW: S9 item text            (slot unused in stock: LIKELY)     */
    { 132, 0, 0xffff00ffu, 0xffb4b4b4u },  /* NEW: S9 value text (dimmer)                                      */
    { 133, 0, 0xffff00ffu, 0xff6e6e6eu },  /* NEW: disabled text                                               */
    { 134, 0, 0xffff00ffu, 0xff5a4a00u },  /* NEW: disabled text on the selection bar                          */
    {   6, 0, 0xffedc414u, 0xffffc400u },  /* gold highlight text -> S9 yellow                          LIKELY  */
    { 254, 0, 0xffedc414u, 0xffffc400u },
    { 248, 0, 0x80edc414u, 0x80ffc400u },
    { 284, 0, 0xe6edc414u, 0xe6ffc400u },
    { 269, 0, 0xff262521u, 0xff000000u },  /* menu tab column / panel colour of theme 2 (0x9f0ada: 0x10b+theme) */
    { 267, 0, 0xff0d0d0du, 0xff000000u },  /* panel colour theme 0                                     LIKELY  */
    { 268, 0, 0xff131418u, 0xff000000u },  /* panel colour theme 1                                     LIKELY  */
    { 270, 0, 0xff2b120bu, 0xff000000u },  /* panel colour theme 3                                     LIKELY  */
    { 271, 0, 0xff384148u, 0xff000000u },  /* help strip background                                    LIKELY  */
};
#define N_PAL (sizeof PAL_THEME / sizeof PAL_THEME[0])

static u32 rgba(u32 v) { return (v << 8) | (v >> 24); }
static u32 rgba_pm(u32 v)
{
    u32 a = v >> 24, r = (v >> 16) & 255, g = (v >> 8) & 255, b = v & 255;
    r = r * a / 255; g = g * a / 255; b = b * a / 255;          /* 0x96434c arithmetic */
    return (r << 24) | (g << 16) | (b << 8) | a;
}
static int apply_palette(void)
{
    int live = (p_peek32(PAL_CUR) == PAL_SRC);
    for (u32 i = 0; i < N_PAL; i++) {
        const pal_ent *p = &PAL_THEME[i];
        int rc = jpoke(PAL_SRC + 4u * p->idx, p->stock, p->s9);
        if (rc == -1) continue;
        if (rc < 0) return rc;
        if (live) {
            if (jpoke(PAL_LIVE + 4u * p->idx, rgba(p->stock), rgba(p->s9)) == -4) return -4;
            if (jpoke(PAL_LIVE_PM + 4u * p->idx, rgba_pm(p->stock), rgba_pm(p->s9)) == -4) return -4;
        }
    }
    return 0;
}

/* ================================================================== 2. widget text colours */
/* record: +0 kind +4 state +8 has_plate +0xc img0 +0xe img1 +0x10 img2 +0x12 fg +0x14 edge +0x16 0.
 * Edges are kept (black outline is invisible on the black S9 background; removing it changes the kind-1 draw path,
 * see 0xa18c60).  fg 0x131 is a pseudo index remapped to 2 (white) by 0xa18c80; plain indices pass through. */
static int apply_colours(void)
{
    for (u32 a = WTAB_LO; a < WTAB_HI; a += 24) {
        u32 w = p_peek32(a + 0x10), e = p_peek32(a + 0x14), st = p_peek32(a + 4);
        u32 fg = w >> 16, img2 = w & 0xffff, nfg = fg;
        if (fg == 0x131 && (e & 0xffff) != 0x12f) nfg = 131;           /* normal text, white -> #E8E8E8 */
        else if (fg == 81) nfg = (st == 17) ? 134 : 133;                 /* disabled grey -> S9 grey */
        else if (fg == 257) nfg = 134;                                   /* disabled + selected */
        if (nfg == fg) continue;
        int rc = jpoke(a + 0x10, w, img2 | (nfg << 16));
        if (rc == -4) return rc;
    }
    return 0;
}

/* ================================================================== 3. image blob (GXTH, tmp/night3THEME/blob.py) */
#define GXTH 0x48545847u
static u32 rd32(const u8 *p) { return p[0] | p[1] << 8 | p[2] << 16 | (u32)p[3] << 24; }
static u32 crc32(const u8 *p, u32 n)
{
    u32 c = 0xffffffffu;
    while (n--) { c ^= *p++; for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xedb88320u & (0u - (c & 1))); }
    return ~c;
}
static int apply_blob(const char *path)
{
    u8 *buf = pool + pool_used;
    u32 room = T2_POOL_BYTES - pool_used;
    int n = p_file_read(path, buf, room);
    if (n < 24) return -2;
    if ((u32)n >= room) return -3;
    if (rd32(buf) != GXTH || (rd32(buf + 4) & 0xffff) != 1) return -2;
    u32 ne = rd32(buf + 8), nr = rd32(buf + 12), ds = rd32(buf + 16), crc = rd32(buf + 20);
    u32 un = (u32)n, left = un - 24u;
    if (ne > left / 24u) return -2;
    left -= 24u * ne;
    if (nr > left / 4u) return -2;
    left -= 4u * nr;
    if (ds != left) return -2;                   /* header + entries + relocs + data must fit exactly */
    u32 hdr = 24u + 24u * ne + 4u * nr;
    u8 *data = buf + hdr;
    if (((u32)data & 3) || crc32(data, ds) != crc) return -2;
    u32 base = (u32)data;
    for (u32 i = 0; i < nr; i++) {                /* validate all relocations before touching the data */
        u32 o = rd32(buf + 24u + 24u * ne + 4u * i);
        if (o > ds || ds - o < 4u || (o & 3u)) return -2;
    }
    for (u32 i = 0; i < nr; i++) *(u32 *)(data + rd32(buf + 24u + 24u * ne + 4u * i)) += base;
    for (u32 i = 0; i < ne; i++) {               /* verify every entry before changing any table word */
        const u8 *e = buf + 24 + 24 * i;
        u32 set = e[0] | e[1] << 8, code = e[2] | e[3] << 8;
        if (set != 2 && set != 3) return -2;
        u32 tab = set == 3 ? SET3_TAB : SET2_TAB, lim = set == 3 ? SET3_N : SET2_N;
        if (code >= lim) return -2;
        u32 o = rd32(e + 4), m = rd32(e + 8);
        if (o > ds || m > ds - o) return -2;     /* start and end pointers must stay inside the blob */
        if (p_peek32(tab + 8 * code) != rd32(e + 12) || p_peek32(tab + 8 * code + 4) != rd32(e + 16)) return -1;
    }
    pool_used = (pool_used + un + 15u) & ~15u;
    for (u32 i = 0; i < ne; i++) {
        const u8 *e = buf + 24 + 24 * i;
        u32 set = e[0] | e[1] << 8, code = e[2] | e[3] << 8;
        u32 tab = set == 3 ? SET3_TAB : SET2_TAB;
        u32 st = base + rd32(e + 4), en = st + rd32(e + 8);
        int rc = jpoke(tab + 8 * code, rd32(e + 12), st);        /* start first: lazy loader skips it */
        if (rc < 0) return rc;
        rc = jpoke(tab + 8 * code + 4, rd32(e + 16), en);
        if (rc < 0) return rc;
    }
    return 0;
}

/* ================================================================== 4. DCW typeface hook (tmp/dayS9/font/dcw_hook.c) */
#define ENTRY_PATH     0x0095d144u   /* stock 2d e9 ff 4f  push.w {r0-r11,lr}   line 0x95d140..0x95d17f */
#define ENTRY_MEASURE  0x0093d5c4u   /* stock 2d e9 f0 4f  push.w {r4-r11,lr}   line 0x93d5c0..0x93d5ff */
#define ORIG_PATH_W    0x4fffe92du
#define ORIG_MEAS_W    0x4ff0e92du
#define FW_VG_CREATE   0x0095f46bu
#define FW_VG_APPEND   0x0095f53fu
#define FW_TXT_CACHE_PURGE 0x00965713u
#define FW_MEAS_CACHE_INIT 0x009622d5u
#define VG_PATH_DATATYPE_S_32 2
#define F32_ONE   0x3f800000u
#define F32_2M16  0x37800000u
typedef u32 (*fw_create_t)(u32, u32, u32, u32, u32, u32, u32);
typedef void (*fw_append_t)(u32, u32, const u8 *, const void *);
#ifdef T2_HOST
static u32 t2_host_vg_create(u32 a0, u32 a1, u32 a2, u32 a3, u32 a4, u32 a5, u32 a6)
{ (void)a0; (void)a1; (void)a2; (void)a3; (void)a4; (void)a5; (void)a6; return 1u; }
static void t2_host_vg_append(u32 path, u32 ns, const u8 *seg, const void *co)
{ (void)path; (void)ns; (void)seg; (void)co; }
#define T2_VG_CREATE t2_host_vg_create
#define T2_VG_APPEND t2_host_vg_append
#else
#define T2_VG_CREATE ((fw_create_t)FW_VG_CREATE)
#define T2_VG_APPEND ((fw_append_t)FW_VG_APPEND)
#endif

static const u8 *g_dcw;
static volatile int g_font_state;
/* S9 text size: the GX80 menu asks for 20-px DCW text (kind 4: cap 28 device px); the S9 menu cap is ~22 px.
 * T2_TEXT_SCALE (percent) shrinks our outlines inside the requested em box and re-centres the cap height on the stock
 * cap centre (0.4765 em), so row layout / measuring stay consistent (widths are reported scaled as well). */
#ifndef T2_TEXT_SCALE
#define T2_TEXT_SCALE 80
#endif
#define MAXC 512
static i32 g_co[MAXC];
static u8  g_seg[256];

#ifdef T2_HOST
static u32 orig_path(const u8 *a, const u16 *c, u32 *yo, u32 *vs) { (void)a; (void)c; (void)yo; (void)vs; return 0; }
static int orig_measure(const u8 *a, const u16 *c, u32 n, i32 *w, i32 *h) { (void)a; (void)c; (void)n; (void)w; (void)h; return 0; }
#else
__attribute__((naked)) static u32 orig_path(const u8 *a, const u16 *c, u32 *yo, u32 *vs)
{ __asm volatile("push.w {r0-r11, lr}\n ldr.w pc, 1f\n .align 2\n1: .word 0x0095d149\n"); }
__attribute__((naked)) static int orig_measure(const u8 *a, const u16 *c, u32 n, i32 *w, i32 *h)
{ __asm volatile("push.w {r4-r11, lr}\n ldr.w pc, 1f\n .align 2\n1: .word 0x0093d5c9\n"); }
#endif

static inline u16 r16a(const u8 *p) { return *(const u16 *)p; }
static inline u32 r32a(const u8 *p) { return *(const u32 *)p; }
/* Validate the complete DynaComware font blob (THEMEDCW.BIN) against its real byte length before any pointer
 * is used by glyph()/t2_dcw_path(). Two style tables (regular/bold) share the code range lo..hi; every non-zero
 * glyph offset must fit an 8-byte header, ns segment bytes (plus alignment), and 2*nc coordinate bytes (the
 * path builder reads an extra word for an odd nc). */
static int dcw_ok(const u8 *b, u32 len)
{
    if (!b || len < 0x20 || len > T2_POOL_BYTES) return 0;
    if (r32a(b) != 0x46574344u || r16a(b + 4) != 1 || r32a(b + 0x1c) != len) return 0;
    u16 lo = r16a(b + 0x0c), hi = r16a(b + 0x0e);
    if (lo > hi) return 0;
    if (r16a(b + 0x10) > MAXC || r16a(b + 0x12) > sizeof g_seg) return 0;
    u32 count = (u32)hi - (u32)lo + 1u;
    for (u32 st = 0; st < 2; st++) {
        u32 toff = r32a(b + 0x14 + 4u * st);
        if (toff < 0x20 || (toff & 3u) || toff > len || count > (len - toff) / 4u) return 0;
        for (u32 i = 0; i < count; i++) {
            u32 goff = r32a(b + toff + 4u * i);
            if (!goff) continue;
            if ((goff & 1u) || goff > len || len - goff < 8u) return 0;
            u32 ns = r16a(b + goff + 2u), nc = r16a(b + goff + 4u);
            if (ns > sizeof g_seg || nc > MAXC) return 0;
            u32 need = 8u + ns + (ns & 1u) + 2u * nc + ((nc & 1u) ? 2u : 0u);
            if (need > len - goff) return 0;
        }
    }
    return 1;
}
static const u8 *glyph(u32 style, u32 code)
{
    u32 lo = r16a(g_dcw + 0x0c), hi = r16a(g_dcw + 0x0e), off;
    if (code < lo || code > hi) return 0;
    off = r32a(g_dcw + r32a(g_dcw + 0x14 + 4 * style) + 4 * (code - lo));
    return off ? g_dcw + off : 0;
}
static int ours(const u8 *attr, const u16 *codes, u32 n)
{
    if (!g_dcw || !attr || !codes || n == 0 || n > 200) return 0;
    if (attr[2] | attr[4] | attr[5] | attr[6] | attr[7] | attr[8] | attr[9]) return 0;
    if (attr[0] == 0 || attr[1] == 0) return 0;
    u32 st = attr[3] ? 1 : 0;
    for (u32 i = 0; i < n; i++) if (!glyph(st, codes[i])) return 0;
    return 1;
}
/* floor(x * scale / 100) without 32-bit overflow (T2_TEXT_SCALE is a shrink percentage, normally <= 100).
 * x = sum(glyph widths) * attr[0] fits u32 for the 200-code cap and a u16 glyph width. */
static u32 scale_percent(u32 x, u32 scale)
{
    if (scale <= 100u) {
        u32 q = x / 100u, r = x % 100u;
        return q * scale + (r * scale) / 100u;
    }
    u32 whole = scale / 100u, rem = scale % 100u;
    if (whole && x > 0xffffffffu / whole) return 0xffffffffu;
    return x * whole + (x / 100u) * rem + ((x % 100u) * rem) / 100u;
}
static i32 sat_add_i32(i32 a, i32 b)
{
    if (b > 0 && a > 0x7fffffff - b) return 0x7fffffff;
    if (b < 0 && a < (-0x7fffffff - 1) - b) return (i32)(-0x7fffffff - 1);
    return a + b;
}
int t2_dcw_measure(const u8 *attr, const u16 *codes, u32 len, i32 *w, i32 *h)
{
    u32 sum = 0;
    len &= 0xffff;
    if (!ours(attr, codes, len)) return orig_measure(attr, codes, len, w, h);
    u32 st = attr[3] ? 1 : 0;
    for (u32 i = 0; i < len; i++) sum += r16a(glyph(st, codes[i]));
    u32 prod = sum * (u32)attr[0];                 /* <= 200 * 65535 * 255: fits u32 */
    *w = (i32)((scale_percent(prod, (u32)T2_TEXT_SCALE) + 500u) / 1000u);
    *h = attr[1];
    return 0;
}
u32 t2_dcw_path(const u8 *attr, const u16 *codes, u32 *yoff, u32 *vscale)
{
    u32 n = 0;
    if (codes) while (n < 201 && codes[n]) n++;
    if (!ours(attr, codes, n)) return orig_path(attr, codes, yoff, vscale);
    u32 st = attr[3] ? 1 : 0;
    i32 kx = (i32)(((u32)attr[0] << 16) * T2_TEXT_SCALE / 100000), ky = (i32)(((u32)attr[1] << 16) * T2_TEXT_SCALE / 100000), pen = 0;
    /* baseline (em units of the requested box): stock 826 at 100 %; 476 + 350 * scale keeps the cap centre fixed */
    i32 base = (i32)((476 + 350 * T2_TEXT_SCALE / 100) * (((u32)attr[1] << 16) / 1000));
    u32 path = T2_VG_CREATE(0, VG_PATH_DATATYPE_S_32, F32_2M16, 0, 0, 0, 0xfff);
    if (!path) return 0;
    for (u32 i = 0; i < n; i++) {
        const u8 *g = glyph(st, codes[i]);
        u32 ns = r16a(g + 2), nc = r16a(g + 4);
        const u8 *sg = g + 8, *cp = sg + ns + (ns & 1);
        if (ns && nc <= MAXC && ns <= sizeof g_seg) {
            for (u32 k = 0; k < nc; k += 2) {
                i32 x = *(const i16 *)(cp + 2 * k), y = *(const i16 *)(cp + 2 * k + 2);
                g_co[k] = sat_add_i32(pen, x * kx); g_co[k + 1] = sat_add_i32(base, -(y * ky));
            }
            for (u32 k = 0; k < ns; k++) g_seg[k] = sg[k];
            T2_VG_APPEND(path, ns, g_seg, g_co);
        }
        u32 adv = (u32)r16a(g) * (u32)kx;          /* <= 65535 * kx: fits u32 */
        if (adv > 0x7fffffffu - (u32)pen) pen = 0x7fffffff;
        else pen = sat_add_i32(pen, (i32)adv);
    }
    if (yoff) *yoff = 0;
    if (vscale) *vscale = F32_ONE;
    return path;
}
static u32 bw(u32 from, u32 to)
{
    i32 off = (i32)(to & ~1u) - (i32)(from + 4);
    u32 s = (off >> 24) & 1, i1 = (off >> 23) & 1, i2 = (off >> 22) & 1;
    u32 j1 = (~(i1 ^ s)) & 1, j2 = (~(i2 ^ s)) & 1;
    return (0xf000 | (s << 10) | ((off >> 12) & 0x3ff)) | ((0x9000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7ff)) << 16);
}
/* runs in the UI task (queued by p_ui_call): no text draw can be in progress */
static u32 font_install_ui(u32 blob, u32 len, u32 a2, u32 a3)
{
    const u8 *b = (const u8 *)blob;
    (void)a2; (void)a3;
    if (!b || len < 0x20 || len > T2_POOL_BYTES || !dcw_ok(b, len)) { g_font_state = -1; return 0; }
    if (p_peek32(ENTRY_PATH) != ORIG_PATH_W || p_peek32(ENTRY_MEASURE) != ORIG_MEAS_W) { g_font_state = -3; return 0; }
    if (nj + 2 > T2_MAX_PATCH) { g_font_state = -4; return 0; }
    u32 m1 = bw(ENTRY_PATH, (u32)t2_dcw_path), m2 = bw(ENTRY_MEASURE, (u32)t2_dcw_measure);
    int r1 = jcode(ENTRY_PATH, ORIG_PATH_W, m1);
    if (r1 < 0) { g_font_state = r1; return 0; }
    int r2 = jcode(ENTRY_MEASURE, ORIG_MEAS_W, m2);
    if (r2 < 0) {
        if (p_peek32(ENTRY_PATH) == m1) { u32 o = ORIG_PATH_W; p_code_patch(ENTRY_PATH, (const u8 *)&o, 4); }
        if (nj && J[nj - 1].addr == ENTRY_PATH) nj--;
        g_font_state = r2; return 0;
    }
    g_dcw = b;
    p_call(FW_TXT_CACHE_PURGE, 2, 0, 0, 0);
    p_call(FW_MEAS_CACHE_INIT, 0, 0, 0, 0);
    g_font_state = 2;
    return 0;
}
static u32 font_remove_ui(u32 a0, u32 a1, u32 a2, u32 a3)
{
    (void)a0; (void)a1; (void)a2; (void)a3;
    u32 o1 = ORIG_PATH_W, o2 = ORIG_MEAS_W;
    if (p_peek32(ENTRY_PATH) == bw(ENTRY_PATH, (u32)t2_dcw_path)) p_code_patch(ENTRY_PATH, (const u8 *)&o1, 4);
    if (p_peek32(ENTRY_MEASURE) == bw(ENTRY_MEASURE, (u32)t2_dcw_measure)) p_code_patch(ENTRY_MEASURE, (const u8 *)&o2, 4);
    p_call(FW_TXT_CACHE_PURGE, 2, 0, 0, 0);
    p_call(FW_MEAS_CACHE_INIT, 0, 0, 0, 0);
    g_dcw = 0; g_font_state = 0;
    return 0;
}
static int apply_font(void)
{
    u8 *buf = pool + pool_used;
    u32 room = T2_POOL_BYTES - pool_used;
    int n = p_file_read(T2_DCW_PATH, buf, room);
    if (n < 0x20) return -2;
    if ((u32)n >= room) return -3;
    if (!dcw_ok(buf, (u32)n)) return -2;
    pool_used = (pool_used + (u32)n + 15) & ~15u;
    g_font_state = 1;
    int t = p_ui_call((u32)font_install_ui | 1, (u32)buf, (u32)n, 0, 0);
    if (t < 0) { g_font_state = 0; return -5; }
    u32 ret = 0;
    int w = ui_wait(t, 3000u, &ret, t2_sleep);                  /* NOVA's task: wait for the real result */
    if (w != 0) return -5;                                     /* pending/unknown: keep state and pool; restore queues removal */
    if (g_font_state < 0) return g_font_state == -4 ? -4 : -5;
    if (g_font_state != 2) return -5;
    return 0;
}

/* ================================================================== 5. layout + background (native-theme2.md §2, §3.2) */
typedef struct { u32 addr, stock, mine; u32 flag; } wpatch;
#define LF_LAYOUT 1
#define LF_BLACK  2
#include "theme2_layout.inc"     /* static const wpatch LAYOUT[] = {...}; generated from the §2 patch list */
#define N_LAYOUT (sizeof LAYOUT / sizeof LAYOUT[0])
static int apply_words(u32 which)
{
    for (u32 i = 0; i < N_LAYOUT; i++) {
        const wpatch *p = &LAYOUT[i];
        if (!(p->flag & which)) continue;
        if (p_peek32(p->addr) != p->stock) return -1;          /* verify all first */
    }
    for (u32 i = 0; i < N_LAYOUT; i++) {
        const wpatch *p = &LAYOUT[i];
        if (!(p->flag & which)) continue;
        int rc = jcode(p->addr, p->stock, p->mine);            /* code or rodata: same cache-safe store */
        if (rc < 0) return rc;
    }
    return 0;
}

/* ================================================================== top level */
static void restore_all(void)
{
    int keep_font = 0;
    if (g_font_state > 0) {
        int t = p_ui_call((u32)font_remove_ui | 1, 0, 0, 0, 0);
        if (t < 0) keep_font = 1;              /* UI task unavailable: hooks stay active and journalled */
        else {
            u32 ret = 0;
            int w = ui_wait(t, 3000u, &ret, t2_sleep);
            if (w == 0) keep_font = g_font_state > 0;   /* job ran: only drop entries if hooks are really off */
            else keep_font = 1;                /* timeout/lost ticket: keep hooks journalled and pool reserved */
        }
    }
    for (u32 i = nj; i-- > 0; ) {
        jent *e = &J[i];
        if (e->addr == ENTRY_PATH || e->addr == ENTRY_MEASURE) continue;   /* removed in the UI task */
        if (p_peek32(e->addr) != e->mine) continue;
        if (j_is_code(i)) p_code_patch(e->addr, (const u8 *)&e->orig, 4);
        else p_poke32(e->addr, e->orig);
    }
    if (keep_font) {                          /* keep only the two pending font hook entries */
        u32 w = 0;
        for (u32 i = 0; i < nj; i++) if (J[i].addr == ENTRY_PATH || J[i].addr == ENTRY_MEASURE) { jset_code(w, j_is_code(i)); J[w++] = J[i]; }
        nj = w;
    } else nj = 0;
    cur_flags = keep_font ? T2_F_FONT : 0;
    if (g_font_state <= 0) pool_used = 0;   /* keep the pool while the UI task may still use the DCW blob */
}
void theme2_restore(void) { restore_all(); }
u32  theme2_flags(void) { return cur_flags; }
u32  theme2_patched_words(void) { return nj; }
int  theme2_font_state(void) { return g_font_state; }

int theme2_apply(u32 flags)
{
    if (cur_flags) restore_all();
    if (g_font_state > 0) return -5;                       /* previous removal still pending in the UI task */
    if (!fw_ok()) return -1;
    pool_used = 0;
    int rc = 0;
    if (flags & T2_F_PALETTE) rc = apply_palette();
    if (rc >= 0 && (flags & T2_F_COLOURS)) rc = apply_colours();
    if (rc >= 0 && (flags & T2_F_IMAGES)) rc = apply_blob(T2_UI_PATH);
    if (rc >= 0 && (flags & (T2_F_LAYOUT | T2_F_BLACKBG)))
        rc = apply_words(((flags & T2_F_LAYOUT) ? LF_LAYOUT : 0) | ((flags & T2_F_BLACKBG) ? LF_BLACK : 0));
    if (rc >= 0 && (flags & T2_F_FONT)) rc = apply_font();
    if (rc < 0) { restore_all(); return rc; }
    cur_flags = flags;
    if (flags & T2_F_REFRESH) p_ui_call(FW_REDRAW | 1, 0, 0, 0, 0);
    return (int)nj;
}
