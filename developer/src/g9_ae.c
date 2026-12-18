/* g9_ae.c -- nightG9F-AE: Min. Shutter Speed for Auto ISO + Auto-ISO lower/upper limits (photo) + upper (video).
 * Data/limit patches consumed by the firmware itself (no AE-loop fighting). GX80 v1.2 program. */
#include "g9_ae.h"
#include "g9ports.h"

#define T_ENTRY   0x467358u      /* default P/A Auto-ISO table entry {s16 Tv_thr, Sv_lo, Sv_hi}: 00 06 00 01 00 05 */
#define T_FLASH1  0x467368u      /* flash table entry: 00 06 00 01 00 01 */
#define T_FLASH2  0x4673bcu      /* flash table entry: 00 06 00 01 00 03 */
#define C_OFS76   0x12f9f2u      /* ldrh.w r5,[ip,#0x76] (focal offset) : bc f8 76 50 */
#define C_MOVHI   0x145876u      /* movw r8,#0x500 (movie Auto-ISO ceiling) : 40 f2 00 58 */
#define C_ECAPP   0x130904u      /* EC application entry: push {r4,r5,r6,lr}; mov r5,r0 : 70 b5 05 46 */

static const u8 o_entry[6]  = {0x00,0x06,0x00,0x01,0x00,0x05};
static const u8 o_flash1[6] = {0x00,0x06,0x00,0x01,0x00,0x01};
static const u8 o_flash2[6] = {0x00,0x06,0x00,0x01,0x00,0x03};
static const u8 o_ofs76[4]  = {0xbc,0xf8,0x76,0x50};
static const u8 o_movhi[4]  = {0x40,0xf2,0x00,0x58};
static const u8 n_ofs76[4]  = {0x00,0x25,0x00,0xbf};   /* movs r5,#0 ; nop */
static const u8 o_ecapp[4]  = {0x70,0xb5,0x05,0x46};

static int g_ok, g_on, g_hook, g_foreign;
static u8 g_ec_patch[4], g_movhi_patch[4], g_entry_patch[6], g_flash1_patch[6], g_flash2_patch[6];
static int g_have_entry, g_have_flash, g_have_ofs76, g_have_movhi;
static i16 g_bias[3];                      /* indexed by firmware metering code out+0: 0 spot, 1 centre, 2 multi; EV*256 */
static u16 g_tramp[4];                     /* displaced push/mov + b.w 0x130908 (executed from NOVA RAM) */

/* Thumb-2 B.W / BL encoder (same as native.c enc_branch) */
static int enc_b(u32 at, u32 to, int link, u8 *out)
{
    i32 off = (i32)((to & ~1u) - (at + 4));
    u32 o, s, i1, i2; u16 h1, h2;
    if (off < -0x1000000 || off > 0xfffffe) return -1;
    o = (u32)off; s = (o >> 24) & 1; i1 = (o >> 23) & 1; i2 = (o >> 22) & 1;
    h1 = (u16)(0xf000u | (s << 10) | ((o >> 12) & 0x3ffu));
    h2 = (u16)((link ? 0xd000u : 0x9000u) | (((~(i1 ^ s)) & 1u) << 13) | (((~(i2 ^ s)) & 1u) << 11) | ((o >> 1) & 0x7ffu));
    out[0] = (u8)h1; out[1] = (u8)(h1 >> 8); out[2] = (u8)h2; out[3] = (u8)(h2 >> 8);
    return 0;
}

typedef void (*ecapp_fn)(u8 *out, i16 *bv, u32 ec, u32 cfg);
/* replaces 0x130904: Bv -= bias(metering) [smaller Bv = brighter], then the original routine via the trampoline */
static void g9_ae_ec_hook(u8 *out, i16 *bv, u32 ec, u32 cfg)
{
    u8 m = out[0];
    if (m < 3 && g_bias[m]) *bv = (i16)(*bv - g_bias[m]);
    ((ecapp_fn)((u32)g_tramp | 1u))(out, bv, ec, cfg);
}

static int same(u32 a, const u8 *b, u32 n) { u32 i; for (i = 0; i < n; i++) if (p_peek8(a + i) != b[i]) return 0; return 1; }
static void put16(u32 a, u16 v) { p_poke8(a, (u8)v); p_poke8(a + 1, (u8)(v >> 8)); }   /* byte writes: no alignment issue */

i16 g9_ae_minss_tv(u8 n)
{
    if (n == 0 || n > 43) return 0x600;
    /* 3584 = 1/16000 (firmware value), step 1/3 EV = 256/3; integer math: 3584 - (256*(n-1)+1)/3 */
    return (i16)(3584 - (i32)((256u * (u32)(n - 1) + 1u) / 3u));
}

/* ISO -> Sv APEX*256 (0 = ISO 100), 1/3-EV grid: find k with 100*2^(k/3) closest */
static i16 iso_sv(u16 iso)
{
    static const u16 t[] = {100,125,160,200,250,320,400,500,640,800,1000,1250,1600,2000,2500,3200,
                            4000,5000,6400,8000,10000,12800,16000,20000,25600};
    u32 k, best = 0; i32 bd = 0x7fffffff;
    for (k = 0; k < sizeof t / sizeof t[0]; k++) { i32 d = (i32)t[k] - (i32)iso; if (d < 0) d = -d; if (d < bd) { bd = d; best = k; } }
    return (i16)((256u * best + 1u) / 3u);
}

/* Thumb-2 T3 MOVW Rd,#imm16 */
static void enc_movw(u8 *o, u32 rd, u32 imm)
{
    u16 h1 = (u16)(0xf240u | ((imm >> 1) & 0x400u) | ((imm >> 12) & 0xfu));
    u16 h2 = (u16)(((imm << 4) & 0x7000u) | (rd << 8) | (imm & 0xffu));
    o[0] = (u8)h1; o[1] = (u8)(h1 >> 8); o[2] = (u8)h2; o[3] = (u8)(h2 >> 8);
}

int g9_ae_init(void)
{
    g_ok = 0; g_foreign = 0;
    if (!same(T_ENTRY, o_entry, 6) || !same(T_FLASH1, o_flash1, 6) || !same(T_FLASH2, o_flash2, 6)) return G9P_ERR_VERSION;
    if (!same(C_OFS76, o_ofs76, 4) || !same(C_MOVHI, o_movhi, 4) || !same(C_ECAPP, o_ecapp, 4)) return G9P_ERR_VERSION;
    {   /* trampoline: 70 b5 05 46 ; b.w 0x130908 */
        u8 t[8]; u32 i;
        t[0] = 0x70; t[1] = 0xb5; t[2] = 0x05; t[3] = 0x46;
        if (enc_b((u32)&g_tramp[2], C_ECAPP + 4, 0, t + 4)) return G9P_ERR_VERSION;
        p_code_patch((u32)g_tramp, t, 8);                 /* writes + cache maintenance */
        for (i = 0; i < 8; i++) if (p_peek8((u32)g_tramp + i) != t[i]) return G9P_ERR_VERSION;
    }
    g_ok = 1;
    return 0;
}

void g9_ae_remove(void)
{
    g_foreign = 0;
    if (g_hook) { if (same(C_ECAPP, g_ec_patch, 4)) p_code_patch(C_ECAPP, o_ecapp, 4); else g_foreign = 1; g_hook = 0; }   /* unhook first: only our hook */
    g_bias[0] = g_bias[1] = g_bias[2] = 0;
    if (g_have_entry) { if (same(T_ENTRY, g_entry_patch, 6)) p_code_patch(T_ENTRY, o_entry, 6); else g_foreign = 1; g_have_entry = 0; }
    if (g_have_flash) {
        if (same(T_FLASH1, g_flash1_patch, 6)) p_code_patch(T_FLASH1, o_flash1, 6); else g_foreign = 1;
        if (same(T_FLASH2, g_flash2_patch, 6)) p_code_patch(T_FLASH2, o_flash2, 6); else g_foreign = 1;
        g_have_flash = 0;
    }
    if (g_have_ofs76) { if (same(C_OFS76, n_ofs76, 4)) p_code_patch(C_OFS76, o_ofs76, 4); else g_foreign = 1; g_have_ofs76 = 0; }
    if (g_have_movhi) { if (same(C_MOVHI, g_movhi_patch, 4)) p_code_patch(C_MOVHI, o_movhi, 4); else g_foreign = 1; g_have_movhi = 0; }
    g_on = 0;
}

int g9_ae_apply(const g9_ae_cfg *c)
{
    i16 lo, hi, vhi, tv;
    u8 b[4];
    u32 i;
    if (!g_ok) return G9P_ERR_VERSION;
    if (!c) return G9P_ERR_ARG;
    if (c->minss_photo > 43 || c->iso_lo_video) return G9P_ERR_ARG;
    for (i = 0; i < 3; i++) if (c->expo_ofs[i] < -6 || c->expo_ofs[i] > 6) return G9P_ERR_ARG;
    lo  = c->iso_lo_photo ? iso_sv(c->iso_lo_photo) : 0x100;
    hi  = c->iso_hi_photo ? iso_sv(c->iso_hi_photo) : 0x500;
    vhi = c->iso_hi_video ? iso_sv(c->iso_hi_video) : 0x500;
    if (lo > 0x500 || hi < 0x100 || hi > 0x800 || vhi < 0x100 || vhi > 0x800 || lo > hi) return G9P_ERR_ARG;
    g9_ae_remove();
    if (g_foreign) return G9P_ERR_STATE;            /* a site we patched was changed by another writer: do not touch it */
    /* Refuse before writing anything if a site we need is not stock any more. */
    if ((c->expo_ofs[0] || c->expo_ofs[1] || c->expo_ofs[2]) && !same(C_ECAPP, o_ecapp, 4)) return G9P_ERR_STATE;
    if ((c->minss_photo || c->iso_lo_photo || c->iso_hi_photo || c->iso_hi_video) && !same(T_ENTRY, o_entry, 6)) return G9P_ERR_STATE;
    if (c->minss_photo && c->minss_flash && (!same(T_FLASH1, o_flash1, 6) || !same(T_FLASH2, o_flash2, 6))) return G9P_ERR_STATE;
    if (c->minss_photo && !same(C_OFS76, o_ofs76, 4)) return G9P_ERR_STATE;
    if (vhi != 0x500 && !same(C_MOVHI, o_movhi, 4)) return G9P_ERR_STATE;
    if (c->expo_ofs[0] || c->expo_ofs[1] || c->expo_ofs[2]) {
        /* cfg order multi, centre, spot -> firmware metering code 2, 1, 0; 1/6 EV = 256/6 */
        g_bias[2] = (i16)(((i32)c->expo_ofs[0] * 128) / 3);
        g_bias[1] = (i16)(((i32)c->expo_ofs[1] * 128) / 3);
        g_bias[0] = (i16)(((i32)c->expo_ofs[2] * 128) / 3);
        if (enc_b(C_ECAPP, (u32)&g9_ae_ec_hook, 0, b)) { g_bias[0] = g_bias[1] = g_bias[2] = 0; return G9P_ERR_STATE; }
        p_code_patch(C_ECAPP, b, 4);
        for (i = 0; i < 4; i++) g_ec_patch[i] = b[i];
        g_hook = 1;
    }
    if (!c->minss_photo && !c->iso_lo_photo && !c->iso_hi_photo && !c->iso_hi_video) return 0;
    tv = c->minss_photo ? g9_ae_minss_tv(c->minss_photo) : 0x600;
    put16(T_ENTRY, (u16)tv); put16(T_ENTRY + 2, (u16)lo); put16(T_ENTRY + 4, (u16)hi);   /* data: no cache flush needed */
    g_entry_patch[0] = (u8)tv; g_entry_patch[1] = (u8)((u16)tv >> 8); g_entry_patch[2] = (u8)lo; g_entry_patch[3] = (u8)(lo >> 8);
    g_entry_patch[4] = (u8)hi; g_entry_patch[5] = (u8)(hi >> 8); g_have_entry = 1;
    if (c->minss_photo && c->minss_flash) {
        put16(T_FLASH1, (u16)tv); put16(T_FLASH2, (u16)tv);
        for (i = 0; i < 6; i++) { g_flash1_patch[i] = o_flash1[i]; g_flash2_patch[i] = o_flash2[i]; }
        g_flash1_patch[0] = (u8)tv; g_flash1_patch[1] = (u8)((u16)tv >> 8);
        g_flash2_patch[0] = (u8)tv; g_flash2_patch[1] = (u8)((u16)tv >> 8);
        g_have_flash = 1;
    }
    if (c->minss_photo) { p_code_patch(C_OFS76, n_ofs76, 4); g_have_ofs76 = 1; }   /* fixed user value: ignore 1/f offset */
    if (vhi != 0x500) { enc_movw(b, 8, (u32)(u16)vhi); p_code_patch(C_MOVHI, b, 4); for (i = 0; i < 4; i++) g_movhi_patch[i] = b[i]; g_have_movhi = 1; }
    g_on = 1;
    return 0;
}
