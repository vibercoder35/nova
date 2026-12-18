/* host test for g9_ae.c patch ownership: remove restores only bytes still equal to NOVA's patches. */
#include <stdio.h>
#include <string.h>
#include <stdint.h>
#include "../src/g9_ae.c"

static u8 m_entry[6], m_flash1[6], m_flash2[6], m_ofs76[4], m_movhi[4], m_ecapp[4];
static int fails, code_writes, hook_writes;
static u8 *mem_at(u32 a, u32 n)
{
    if (a >= T_ENTRY && n <= sizeof m_entry && a - T_ENTRY <= sizeof m_entry - n) return m_entry + (a - T_ENTRY);
    if (a >= T_FLASH1 && n <= sizeof m_flash1 && a - T_FLASH1 <= sizeof m_flash1 - n) return m_flash1 + (a - T_FLASH1);
    if (a >= T_FLASH2 && n <= sizeof m_flash2 && a - T_FLASH2 <= sizeof m_flash2 - n) return m_flash2 + (a - T_FLASH2);
    if (a >= C_OFS76 && n <= sizeof m_ofs76 && a - C_OFS76 <= sizeof m_ofs76 - n) return m_ofs76 + (a - C_OFS76);
    if (a >= C_MOVHI && n <= sizeof m_movhi && a - C_MOVHI <= sizeof m_movhi - n) return m_movhi + (a - C_MOVHI);
    if (a >= C_ECAPP && n <= sizeof m_ecapp && a - C_ECAPP <= sizeof m_ecapp - n) return m_ecapp + (a - C_ECAPP);
    return 0;
}
u8 p_peek8(u32 a) { u8 *p = mem_at(a, 1); return p ? *p : (a >= 0x10000u ? *(const volatile u8 *)(uintptr_t)a : 0); }
void p_poke8(u32 a, u8 v) { u8 *p = mem_at(a, 1); if (p) *p = v; }
u16 p_peek16(u32 a) { (void)a; return 0; }
u32 p_peek32(u32 a) { (void)a; return 0; }
void p_poke16(u32 a, u16 v) { (void)a; (void)v; }
void p_poke32(u32 a, u32 v) { (void)a; (void)v; }
void p_code_patch(u32 a, const u8 *b, u32 n)
{
    u8 *p = mem_at(a, n);
    if (p) { memcpy(p, b, n); if (a == C_ECAPP) hook_writes++; else code_writes++; }
    else memcpy((void *)(uintptr_t)a, b, n);         /* g_tramp in the host image (-no-pie) */
}
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
int p_ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return -1; }

#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
static void stock(void)
{
    memcpy(m_entry, o_entry, 6); memcpy(m_flash1, o_flash1, 6); memcpy(m_flash2, o_flash2, 6);
    memcpy(m_ofs76, o_ofs76, 4); memcpy(m_movhi, o_movhi, 4); memcpy(m_ecapp, o_ecapp, 4);
}
int main(void)
{
    stock();
    CHECK(g9_ae_init() == 0 && g_ok == 1, "g9_ae_init verifies stock bytes");
    g9_ae_cfg c; memset(&c, 0, sizeof c);
    c.minss_photo = 19; c.minss_flash = 1; c.expo_ofs[0] = 1;
    int r = g9_ae_apply(&c);
    CHECK(r == 0 && g_hook == 1 && g_have_entry == 1 && g_have_flash == 1 && g_have_ofs76 == 1,
          "g9_ae_apply patches entry, flash, offset hook and EC hook");
    CHECK(memcmp(m_entry, o_entry, 6) != 0 && memcmp(m_flash1, o_flash1, 6) != 0 && memcmp(m_ecapp, o_ecapp, 4) != 0,
          "g9_ae_apply changes the firmware bytes");
    memcpy(m_flash1, "\xAA\xBB\xCC\xDD\xEE\x01", 6);   /* another writer replaced one site */
    memcpy(m_ecapp, "\x99\x88\x77\x66", 4);
    g9_ae_remove();
    CHECK(memcmp(m_entry, o_entry, 6) == 0, "g9_ae_remove restores entry bytes that still match ours");
    CHECK(memcmp(m_flash2, o_flash2, 6) == 0, "g9_ae_remove restores the untouched flash entry");
    CHECK(memcmp(m_flash1, "\xAA\xBB\xCC\xDD\xEE\x01", 6) == 0, "g9_ae_remove leaves a foreign flash patch untouched");
    CHECK(memcmp(m_ecapp, "\x99\x88\x77\x66", 4) == 0, "g9_ae_remove leaves a foreign EC hook untouched");
    CHECK(memcmp(m_ofs76, o_ofs76, 4) == 0 && g_hook == 0 && g_on == 0, "g9_ae_remove restores its offset patch and clears state");

    /* after a foreign overwrite, apply must refuse instead of writing over it */
    memset(&c, 0, sizeof c); c.minss_photo = 19; c.minss_flash = 1; c.expo_ofs[0] = 1;
    r = g9_ae_apply(&c);
    CHECK(r == G9P_ERR_STATE && memcmp(m_flash1, "\xAA\xBB\xCC\xDD\xEE\x01", 6) == 0 &&
          memcmp(m_ecapp, "\x99\x88\x77\x66", 4) == 0 && memcmp(m_entry, o_entry, 6) == 0,
          "g9_ae_apply refuses when a foreign patch remains");

    /* foreign stock-data site before writing anything: no partial apply */
    stock(); g_ok = 1; memset(&c, 0, sizeof c); c.minss_photo = 19; c.minss_flash = 1;
    memcpy(m_flash2, "\x11\x22\x33\x44\x55\x66", 6);
    r = g9_ae_apply(&c);
    CHECK(r == G9P_ERR_STATE && memcmp(m_entry, o_entry, 6) == 0 && memcmp(m_flash1, o_flash1, 6) == 0 &&
          memcmp(m_flash2, "\x11\x22\x33\x44\x55\x66", 6) == 0,
          "g9_ae_apply refuses before writing when a needed site is foreign");

    /* foreign EC hook site: expo-only apply refuses */
    stock(); g_ok = 1; memset(&c, 0, sizeof c); c.expo_ofs[1] = -2;
    memcpy(m_ecapp, "\x44\x33\x22\x11", 4);
    r = g9_ae_apply(&c);
    CHECK(r == G9P_ERR_STATE && memcmp(m_ecapp, "\x44\x33\x22\x11", 4) == 0,
          "g9_ae_apply refuses to overwrite a foreign EC hook");

    /* a foreign overwrite found by g9_ae_remove during re-apply also blocks the new apply */
    stock(); g_ok = 1; memset(&c, 0, sizeof c); c.minss_photo = 19; c.minss_flash = 1; c.expo_ofs[0] = 1;
    CHECK(g9_ae_apply(&c) == 0, "g9_ae_apply sets up a patch set for the re-apply ownership test");
    m_entry[1] = 0x5a;
    r = g9_ae_apply(&c);
    CHECK(r == G9P_ERR_STATE && m_entry[1] == 0x5a, "g9_ae_apply refuses after remove skips a foreign patch");

    /* a fresh apply with the video ISO ceiling only: the EC hook plus movw patch restore cleanly */
    stock(); g_ok = 1; memset(&c, 0, sizeof c); c.iso_hi_video = 4000; c.expo_ofs[1] = -2;
    r = g9_ae_apply(&c);
    CHECK(r == 0 && g_have_movhi == 1 && memcmp(m_movhi, o_movhi, 4) != 0, "g9_ae_apply patches the movie ISO ceiling");
    g9_ae_remove();
    CHECK(memcmp(m_movhi, o_movhi, 4) == 0 && memcmp(m_ecapp, o_ecapp, 4) == 0 && memcmp(m_entry, o_entry, 6) == 0,
          "g9_ae_remove restores the movie ceiling and EC hook");
    if (!fails) printf("PASS g9ae\n");
    return fails ? 1 : 0;
}
