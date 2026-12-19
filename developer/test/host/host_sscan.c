/* host test for expo.c sscan_off ownership: restore the hook only if our patch bytes are still present. */
#include <stdio.h>
#include <string.h>
#include "../src/expo.c"

static u8 m_hook[4], m_mode, m_cap[3];
static u16 m_tv;
static int fails, hook_patches;
u8 p_peek8(u32 a)
{
    if (a == D_MODE) return m_mode;
    if (a >= SS_CAP && a < SS_CAP + 3u) return m_cap[a - SS_CAP];
    if (a >= HOOK_AT && a < HOOK_AT + 4u) return m_hook[a - HOOK_AT];
    return 0;
}
u16 p_peek16(u32 a) { if (a == S_TV) return m_tv; return 0; }
u32 p_peek32(u32 a) { (void)a; return 0; }
void p_poke8(u32 a, u8 v) { (void)a; (void)v; }
void p_poke32(u32 a, u32 v) { (void)a; (void)v; }
void p_code_patch(u32 a, const u8 *b, u32 n)
{
    if (a == HOOK_AT && n == 4) { memcpy(m_hook, b, 4); hook_patches++; }
}
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
int p_ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return -1; }
u32 p_ticks(void) { return 0; }
int p_recording(void) { return 0; }

#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
static void reset_sites(void)
{
    memset(m_hook, 0, 4); memcpy(m_hook, HOOK_ORIG, 4);
    m_mode = 0x0d; m_cap[0] = 0x12; m_cap[1] = 0; m_cap[2] = 1; m_tv = 0x0600;
    ss_patched = 0; ss_hz = 0; hook_patches = 0;
}
static int hook_is_ours(void) { return memcmp(m_hook, ss_patch, 4) == 0 && memcmp(m_hook, HOOK_ORIG, 4) != 0; }
int main(void)
{
    reset_sites();
    CHECK(sscan_set(5000) == 0 && ss_patched == 1 && hook_is_ours(), "sscan_set patches the hook and records our bytes");
    int n0 = hook_patches;
    CHECK(sscan_set(6000) == 0 && ss_patched == 1 && hook_patches == n0 && ss_hz == 6000 && hook_is_ours(),
          "second sscan_set keeps our hook without rewriting it");
    memcpy(m_hook, "\x01\x02\x03\x04", 4);         /* another writer changed the hook site */
    sscan_off();
    CHECK(ss_patched == 0 && ss_hz == 0 && memcmp(m_hook, "\x01\x02\x03\x04", 4) == 0,
          "sscan_off leaves a foreign hook untouched");
    reset_sites();
    CHECK(sscan_set(5000) == 0 && ss_patched == 1 && hook_is_ours(), "restore test setup patches again");
    sscan_off();
    CHECK(ss_patched == 0 && memcmp(m_hook, HOOK_ORIG, 4) == 0 && ss_hz == 0, "sscan_off restores the original hook bytes");
    reset_sites();
    CHECK(sscan_set(5000) == 0 && ss_patched == 1 && hook_is_ours(), "setup for changed-hook test");
    memcpy(m_hook, "\xAA\xBB\xCC\xDD", 4);           /* another writer replaced our hook */
    CHECK(sscan_set(6000) == -4 && ss_patched == 0 && ss_hz == 0 && memcmp(m_hook, "\xAA\xBB\xCC\xDD", 4) == 0,
          "sscan_set refuses a hook changed after install and clears state");
    reset_sites();
    memcpy(m_hook, "\xAA\xBB\xCC\xDD", 4);           /* hook was already foreign before sscan_set */
    CHECK(sscan_set(5000) == -4 && ss_patched == 0 && ss_hz == 0 && memcmp(m_hook, "\xAA\xBB\xCC\xDD", 4) == 0,
          "sscan_set refuses a foreign hook instead of reporting success");
    /* enc_bw: Thumb-2 B.W (T4) only reaches +/-16 MiB; farther targets must be rejected, not wrapped */
    { u8 o[4];
      CHECK(enc_bw(0x28498eu, 0x284992u + 0xfffffeu, o) == 0, "enc_bw accepts the largest positive branch offset");
      CHECK(enc_bw(0x28498eu, 0x284992u - 0x1000000u, o) == 0, "enc_bw accepts the largest negative branch offset");
      CHECK(enc_bw(0x28498eu, 0x284992u + 0x1000004u, o) == -1, "enc_bw rejects a forward branch beyond 16 MiB");
      CHECK(enc_bw(0x28498eu, 0x284992u - 0x1000001u, o) == -1, "enc_bw rejects a backward branch beyond 16 MiB"); }
    if (!fails) printf("PASS sscan\n");
    return fails ? 1 : 0;
}
