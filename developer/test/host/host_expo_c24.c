/* Host test for expo.c c24 restore ownership (C24 crop and c24_fw_raw full-height paths). */
#include <stdio.h>
#include <string.h>
#include "../src/expo.c"

struct byte_slot { u32 a; u8 v; };
static struct byte_slot M[256]; static int nm;
static int find_slot(u32 a) { for (int i = 0; i < nm; i++) if (M[i].a == a) return i; return -1; }
static void put_byte(u32 a, u8 v) { int i = find_slot(a); if (i < 0 && nm < 256) { i = nm++; M[i].a = a; } if (i >= 0) M[i].v = v; }
static void put_bytes(u32 a, const u8 *b, u32 n) { for (u32 k = 0; k < n; k++) put_byte(a + k, b[k]); }
u8 p_peek8(u32 a) { int i = find_slot(a); return i >= 0 ? M[i].v : 0; }
u16 p_peek16(u32 a) { return (u16)(p_peek8(a) | (u16)p_peek8(a + 1) << 8); }
u32 p_peek32(u32 a) { return (u32)p_peek16(a) | (u32)p_peek16(a + 2) << 16; }
void p_poke8(u32 a, u8 v) { put_byte(a, v); }
void p_poke32(u32 a, u32 v) { for (int k = 0; k < 4; k++) put_byte(a + k, (u8)(v >> (8 * k))); }
void p_code_patch(u32 a, const u8 *b, u32 n) { put_bytes(a, b, n); }
int p_ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 1; }
u32 p_ticks(void) { return 0; }
int p_recording(void) { return 0; }
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
static void seed_all(void)
{
    nm = 0;
    for (u32 i = 0; i < N(PE24); i++) put_bytes(PE24[i].addr, PE24[i].orig, PE24[i].n);
    for (u32 i = 0; i < N(PA); i++) put_bytes(PA[i].addr, PA[i].orig, PA[i].n);
    for (u32 i = 0; i < N(PT8); i++) put_bytes(PT8[i].addr, PT8[i].orig, PT8[i].n);
    for (u32 i = 0; i < N(PFW); i++) put_bytes(PFW[i].addr, PFW[i].orig, PFW[i].n);
    put_byte(S_BASE + 0x1db, 0x28);
    put_byte(0x006ba8dc, 0x0a);
    put_byte(0x01f5d0c8u + 0x34e, 0x00); put_byte(0x01f5d0c8u + 0x34f, 0x03);
    c24_state = C24_OFF; c24_fw_full = 0;
}
int main(void)
{
    seed_all();
    CHECK(c24_set(C24_2400_CROP) == 0 && c24_state == C24_2400_CROP, "c24_set applies the crop mode");
    CHECK(same(PE24[0].addr, PE24[0].val, PE24[0].n) && same(PT8[0].addr, PT8[0].val, PT8[0].n),
          "crop mode writes PE24 and PT8 values");
    put_byte(PE24[0].addr, 0x55);                       /* foreign write replaces one owned PE24 site */
    CHECK(c24_set(C24_OFF) == 0 && c24_state == C24_OFF, "c24_set(C24_OFF) runs");
    CHECK(p_peek8(PE24[0].addr) == 0x55, "c24 restore leaves a foreign PE24 site untouched");
    CHECK(same(PE24[1].addr, PE24[1].orig, PE24[1].n) && same(PT8[0].addr, PT8[0].orig, PT8[0].n),
          "c24 restore returns owned PE24/PT8 sites to stock");

    seed_all();
    c24_full = 1;
    CHECK(c24_fw_raw(1, 1) == 0 && c24_fw_full == 1, "c24_fw_raw applies full-height sensor mode");
    c24_full = 0;
    CHECK(p_peek32(0x006b5c50) == 1 && p_peek32(0x006ba8d0) == 1, "full-height override writes sensor mode 1");
    put_byte(PFW[1].addr, 0x66);                        /* foreign write replaces one ordinary PFW site */
    CHECK(c24_fw_raw(0, 0) == 0 && c24_fw_full == 0, "c24_fw_raw(0) runs");
    CHECK(p_peek8(PFW[1].addr) == 0x66, "c24_fw_raw restore leaves a foreign PFW site untouched");
    CHECK(same(0x006b5c50, PFW[3].orig, 4), "full-height override site 3 restored");
    CHECK(same(0x006ba8d0, PFW[9].orig, 4) && same(PFW[0].addr, PFW[0].orig, PFW[0].n),
          "full-height restore returns owned PFW sites to stock");

    /* Rec Quality must already be 4K 24p (qid 0x28); c24_poll undoes the mode when it changes */
    seed_all();
    put_byte(S_BASE + 0x1db, 0x27);
    CHECK(c24_set(C24_2400_CROP) == -8 && c24_state == C24_OFF && same(PE24[0].addr, PE24[0].orig, PE24[0].n),
          "c24_set refuses a Rec Quality other than 4K 24p without touching the tables");
    seed_all();
    CHECK(c24_set(C24_2400_CROP) == 0 && c24_state == C24_2400_CROP, "c24 mode set for the poll test");
    put_byte(S_BASE + 0x1db, 0x29);
    c24_poll();
    CHECK(c24_state == C24_OFF && c24_reason_get() == 1 && same(PE24[0].addr, PE24[0].orig, PE24[0].n),
          "c24_poll undoes the mode when Rec Quality leaves 4K 24p");
    seed_all();
    CHECK(c24_set(C24_2400_CROP) == 0 && c24_state == C24_2400_CROP, "c24 mode set for the keep test");
    c24_poll();
    CHECK(c24_state == C24_2400_CROP && same(PE24[0].addr, PE24[0].val, PE24[0].n),
          "c24_poll keeps the mode while Rec Quality stays 4K 24p");
    if (!fails) printf("PASS expo_c24\n");
    return fails ? 1 : 0;
}
