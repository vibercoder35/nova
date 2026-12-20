/* g9_night.c -- feature 3: Night Mode for the GX80 v1.2 (NOVA, pass nightG9F).
 * See g9_night.h for the mechanism and tmp/nightG9F/sections/feature3.md for the evidence.
 *
 * Firmware objects used (v1.2, all CERTAIN from code read unless noted):
 *   MTX table   0x1d75f44 + i*8 + out*4, i = 0..32  -> register 0x7c05646c + 4*i, out 0 = LCD, 1 = EVF
 *   MTX state   0x1d75f3c: 0/1 = commit LCD/EVF variant on the next frame, 2 = idle (0x2d3670, per-frame path
 *               0x32676e -> 0x2e6d88 -> b.w 0x2d3670); 0x2d3634(out) sets it to `out` on every LCD/EVF switch.
 *   MTX flag    0x1d75f40: cleared by 0x2d3634 (not used by us)
 *   active out  [0x1d766c4] (getter 0x2b6c9c): 0 LCD, 1 EVF (other values: HDMI etc. -> we do nothing)
 *   per channel (11 words): +0 enable, +1/+2 log2 segment widths (nibble k = segment k, low nibble first),
 *               +3..+10 increments (u16 pairs, low half = even segment). Identity = widths 4, increments 16.
 *   channel order R, G, B: LIKELY (the red-tint offset 0x7c056434[15:0] is channel 1's offset in writer 0xd6cb2,
 *               blue tint 0x7c056434[31:16] channel 3's).
 */
#include "g9ports.h"
void p_poke32_j(u32 a, u32 v);             /* fw.c: write plus warm-restart journal (table survives a warm restart) */

#define MTX_STATE   0x01d75f3cu
#define MTX_TABLE   0x01d75f44u
#define MTX_WORDS   33u
#define ACT_OUT     0x01d766c4u
#define HW_MTX      0x7c05646cu
#define HW_SAT      0x7c056418u     /* [15:0] chroma (saturation) gain, Q6 0x40 = 1.0, written by 0x2f8ff0 -> 0xd6aec
                                       from table 0x1d74a34 (user Saturation -5..+5 -> 40..88); [31:16] not ours */
#define IRQ_LOCK    0x00031cccu     /* ARM: returns old CPSR */
#define IRQ_RESTORE 0x00031d60u     /* ARM: (old CPSR)       */

/* ---- state ---- */
static u32 orig_tab[2 * MTX_WORDS];     /* table as found at the first install (identity, disabled in the dumps) */
static u8  have_orig, installed, verified, master;
static g9_night_cfg cur = G9_NIGHT_CFG_DEFAULT;
static u32 want[2][MTX_WORDS];          /* what each output variant should hold while installed */
static u16 fw_sat = 0x40;               /* last firmware chroma gain seen (restored when we stop forcing 0) */
static u8  sat_forced;

static u32 tab_addr(u32 i, u32 out) { return MTX_TABLE + i * 8u + out * 4u; }

/* ---- code / data verification ---- */
struct chk { u32 addr; u32 val; };
static const struct chk checks[] = {
    { 0x002d3670, 0x4d14b570 },     /* commit fn: push {r4-r6,lr}; ldr r5,=MTX_STATE        */
    { 0x002d3674, 0x682b2100 },     /* movs r1,#0; ldr r3,[r5]                              */
    { 0x002d3678, 0xd00f2b02 },     /* cmp r3,#2; beq                                       */
    { 0x002d3684, 0xeb023480 },     /* adds r4,#0x80; add.w r6,r2,r1,lsl #3                  */
    { 0x002d3688, 0xf85606c1 },     /* (cont.) ldr.w r6,[r6,r3,lsl #2]                       */
    { 0x002d368c, 0xc0406023 },
    { 0x002d36c4, MTX_STATE },      /* literal pool                                         */
    { 0x002d36c8, HW_MTX },
    { 0x002d3634, 0xa11ab510 },     /* switch fn 0x2d3634 entry                             */
    { 0x002e6dac, 0xbc60f7ec },     /* b.w 0x2d3670 at the end of the per-frame handler      */
    { 0x002e6d6c, 0xf7ec4650 },     /* mov r0,sl; bl 0x2d3634 (LCD/EVF switch path)         */
    { 0x002b6c9c, 0x68004871 },     /* active-output getter: ldr r0,=..; ldr r0,[r0]        */
    { 0x002b6e64, ACT_OUT },
};

static int table_identity(void)              /* stock identity table: enable 0/1, widths 4, increments 16 */
{
    for (u32 out = 0; out < 2; out++) for (u32 ch = 0; ch < 3; ch++) {
        u32 b = ch * 11u;
        if (p_peek32(tab_addr(b, out)) > 1u) return 0;
        if (p_peek32(tab_addr(b + 1u, out)) != 0x44444444u || p_peek32(tab_addr(b + 2u, out)) != 0x44444444u) return 0;
        for (u32 i = 3; i < 11; i++) if (p_peek32(tab_addr(b + i, out)) != 0x00100010u) return 0;
    }
    return 1;
}
int g9_night_init(void)
{
    u32 i;
    verified = 0;
    for (i = 0; i < sizeof(checks) / sizeof(checks[0]); i++)
        if (p_peek32(checks[i].addr) != checks[i].val) { p_log("night: fw mismatch"); return G9P_ERR_VERSION; }
    if (!table_identity()) { p_log("night: table?"); return G9P_ERR_VERSION; }
    verified = 1;
    return 0;
}

/* ---- curve builder ---- */
static void build_channel(u32 *w, u32 inc)     /* inc 0..16 per 16-wide segment (16 = identity) */
{
    u32 k, pair = inc | (inc << 16);
    w[0] = 1;                       /* enable */
    w[1] = 0x44444444;              /* segments 0..7 width 2^4 */
    w[2] = 0x44444444;              /* segments 8..15 */
    for (k = 0; k < 8; k++) w[3 + k] = pair;
}

static u32 level_inc(u32 level)
{
    if (level < G9_NIGHT_LEVEL_MIN) level = G9_NIGHT_LEVEL_MIN;
    if (level > G9_NIGHT_LEVEL_MAX) level = G9_NIGHT_LEVEL_MAX;
    return (16u * level + 2u) / 5u; /* 3, 6, 10, 13, 16 */
}

static void build_variant(u32 out, int on, u32 level)
{
    u32 i;
    if (!on) { for (i = 0; i < MTX_WORDS; i++) want[out][i] = orig_tab[i * 2 + out]; return; }
    build_channel(&want[out][0], level_inc(level));   /* R */
    build_channel(&want[out][11], 0);                 /* G -> 0 */
    build_channel(&want[out][22], 0);                 /* B -> 0 */
}

static u32 active_out(void) { return p_peek32(ACT_OUT); }

static int table_matches_want(void)
{
    for (u32 out = 0; out < 2; out++)
        for (u32 i = 0; i < MTX_WORDS; i++)
            if (p_peek32(tab_addr(i, out)) != want[out][i]) return 0;
    return 1;
}

/* write both variants and request a commit for the active output, with IRQs off so that the per-frame commit
 * never sees a half-written table. On restore, only words that still hold our installed value are written back:
 * a value changed by the firmware or another writer is left alone. */
static void write_table(int restore)
{
    u32 i, out, cpsr, a = active_out();
    cpsr = p_call(IRQ_LOCK, 0, 0, 0, 0);
    for (out = 0; out < 2; out++)
        for (i = 0; i < MTX_WORDS; i++) {
            u32 addr = tab_addr(i, out);
            if (restore && p_peek32(addr) != want[out][i]) continue;   /* foreign value: keep it */
            p_poke32_j(addr, restore ? orig_tab[i * 2 + out] : want[out][i]);
        }
    if (a <= 1) p_poke32(MTX_STATE, a);
    p_call(IRQ_RESTORE, cpsr, 0, 0, 0);
}

/* luminance mode: force the chroma gain of the shared output stage to 0 while the ACTIVE output is in night mode.
 * The firmware rewrites this field on saturation / brightness changes and output switches (0x2f90a6 -> 0x2f8ff0);
 * the poll notices, remembers the new firmware value and forces 0 again. */
static int luma_wanted(void)
{
    u32 a = active_out();
    if (!installed || !cur.luma || a > 1) return 0;
    return a == 0 ? cur.lcd_on : cur.evf_on;
}

static void sat_write(u16 v)
{
    u32 cpsr = p_call(IRQ_LOCK, 0, 0, 0, 0);
    p_poke32(HW_SAT, (p_peek32(HW_SAT) & 0xffff0000u) | v);
    p_call(IRQ_RESTORE, cpsr, 0, 0, 0);
}

static void sat_update(void)
{
    u16 v = (u16)p_peek32(HW_SAT);
    if (luma_wanted()) {
        if (v != 0) { fw_sat = v; sat_write(0); }
        sat_forced = 1;
    } else if (sat_forced) {
        if (v == 0) sat_write(fw_sat);  /* only undo our own 0; a firmware rewrite meanwhile is kept */
        sat_forced = 0;
    }
}

int g9_night_active(void) { return installed; }

int g9_night_apply(const g9_night_cfg *c)
{
    u32 i;
    if (!verified) return G9P_ERR_VERSION;
    if (!c || c->lcd_on > 1 || c->evf_on > 1 || c->luma > 1) return G9P_ERR_ARG;
    if (!c->lcd_on && !c->evf_on) {
        cur.lcd_on = 0; cur.lcd_level = c->lcd_level; cur.evf_on = 0;
        cur.evf_level = c->evf_level; cur.luma = c->luma; master = 0;
        g9_night_remove();
        return 0;
    }
    if (!installed) {
        if (!table_identity()) return G9P_ERR_STATE;   /* a stale/foreign table is not a valid restore target */
        for (i = 0; i < MTX_WORDS; i++) {
            orig_tab[i * 2]     = p_peek32(tab_addr(i, 0));
            orig_tab[i * 2 + 1] = p_peek32(tab_addr(i, 1));
        }
        have_orig = 1;
    } else if (!table_matches_want()) {
        return G9P_ERR_STATE;                          /* changed by another writer: do not overwrite it */
    }
    cur.lcd_on = c->lcd_on; cur.lcd_level = c->lcd_level; cur.evf_on = c->evf_on;
    cur.evf_level = c->evf_level; cur.luma = c->luma;      /* field copies: no memcpy in freestanding code */
    master = 1;
    build_variant(0, c->lcd_on, c->lcd_level);
    build_variant(1, c->evf_on, c->evf_level);
    write_table(0);
    installed = 1;
    sat_update();
    return 0;
}

void g9_night_remove(void)
{
    if (installed && have_orig) write_table(1);
    installed = 0;
    have_orig = 0;                   /* next apply must revalidate the table before snapshotting it */
    master = 0;
    sat_update();                    /* gives the chroma gain back if we forced it */
}

/* The firmware re-commits our table itself on every LCD/EVF switch. Only a display re-initialisation that loads its
 * static register list (0x515bec.., channel enables 0) could drop the curves; detect that from the hardware
 * registers (the firmware reads this block too, 0x36cc08 does read-modify-write on 0x7c056434) and ask again. */
void g9_night_poll(void)
{
    u32 a, i;
    if (!installed) return;
    sat_update();
    a = active_out();
    if (a > 1) return;
    if (p_peek32(MTX_STATE) != 2) return;            /* commit already pending */
    for (i = 0; i < MTX_WORDS; i += 11)              /* enables + first increment word of each channel */
        if (p_peek32(HW_MTX + 4 * i) != want[a][i] || p_peek32(HW_MTX + 4 * (i + 3)) != want[a][i + 3]) {
            p_poke32(MTX_STATE, a);
            return;
        }
}

int g9_night_toggle(void)
{
    g9_night_cfg c;
    c.lcd_on = cur.lcd_on; c.lcd_level = cur.lcd_level; c.evf_on = cur.evf_on;
    c.evf_level = cur.evf_level; c.luma = cur.luma;
    if (!verified) return G9P_ERR_VERSION;
    if (installed) { g9_night_remove(); master = 0; return 0; }
    if (!c.lcd_on && !c.evf_on) { c.lcd_on = 1; c.evf_on = 1; }
    if (!c.lcd_level) c.lcd_level = 3;
    if (!c.evf_level) c.evf_level = 3;
    return g9_night_apply(&c) == 0 ? 1 : G9P_ERR_STATE;
}
