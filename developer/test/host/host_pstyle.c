/* Host test for pstyle.c: row/family restores keep foreign pointer/bytes untouched. */
#include <stdio.h>
#include <string.h>
#define PS_HOST 1
#include "../src/pstyle.c"
#include "../src/monograin.c"

static u8 desc[PS_DESC_ROWS * 0x18], fam[PS_FAMILIES * PS_FAMILY_SIZE];
static int in_desc(u32 a) { return a >= PS_DESC_TABLE && a < PS_DESC_TABLE + sizeof desc; }
static int in_fam(u32 a) { return a >= PS_FAMILY_TABLE && a < PS_FAMILY_TABLE + sizeof fam; }
u8 p_peek8(u32 a) { if (in_desc(a)) return desc[a - PS_DESC_TABLE]; if (in_fam(a)) return fam[a - PS_FAMILY_TABLE]; return 0; }
u16 p_peek16(u32 a) { return (u16)(p_peek8(a) | (u16)p_peek8(a + 1) << 8); }
u32 p_peek32(u32 a) { return (u32)p_peek16(a) | (u32)p_peek16(a + 2) << 16; }
void p_poke8(u32 a, u8 v) { if (in_desc(a)) desc[a - PS_DESC_TABLE] = v; else if (in_fam(a)) fam[a - PS_FAMILY_TABLE] = v; }
void p_poke16(u32 a, u16 v) { p_poke8(a, (u8)v); p_poke8(a + 1, (u8)(v >> 8)); }
void p_poke32(u32 a, u32 v) { p_poke16(a, (u16)v); p_poke16(a + 2, (u16)(v >> 16)); }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
static void seed(void)
{
    for (int r = 0; r < PS_DESC_ROWS; r++) for (int k = 0; k < 6; k++) {
        u32 v = rom_desc[r * 6 + k]; memcpy(desc + r * 0x18 + 4 * k, &v, 4);
    }
    for (int f = 0; f < PS_FAMILIES; f++) memcpy(fam + f * PS_FAMILY_SIZE, &rom_fam[f * PS_FAMILY_SIZE], PS_FAMILY_SIZE);
    memset(fam_touch, 0, sizeof fam_touch);
    memset(fam_src, 0, sizeof fam_src);
}
int main(void)
{
    u8 rec[42]; memset(rec, 7, sizeof rec);
    seed();
    CHECK(pstyle_install_curve(0, rec, PS_A | PS_B | PS_C | PS_D) == 0, "install curve on row 0");
    p_poke32(PS_DESC_TABLE + 0x18 * 0 + 8, 0x12345678u);   /* foreign pointer replaces slot B */
    pstyle_restore_row(0);
    CHECK(p_peek32(PS_DESC_TABLE + 4) == rom_desc[1] && p_peek32(PS_DESC_TABLE + 12) == rom_desc[3] &&
          p_peek32(PS_DESC_TABLE + 16) == rom_desc[4], "row restore restores owned slots");
    CHECK(p_peek32(PS_DESC_TABLE + 8) == 0x12345678u, "row restore leaves a foreign pointer untouched");

    seed();
    pstyle_family_copy_rom(0, 0);
    pstyle_family_set16(0, 0x10, 0x1234); pstyle_family_set8(0, 0x20, 0x77);
    fam[0x11] = 0xAA; fam[0x20] = 0xBB;                 /* foreign bytes in an owned pair and an owned byte */
    pstyle_restore_family(0);
    CHECK(fam[0x10] == rom_fam[0x10] && fam[0x11] == 0xAA, "family restore restores only the owned matching byte");
    CHECK(fam[0x20] == 0xBB, "family restore leaves a foreign byte untouched");
    CHECK(memcmp(fam + 0x12, &rom_fam[0x12], 0x0e) == 0, "untouched family bytes stay stock");

    seed();
    pstyle_family_set16(0, 0x10, 0x4321); pstyle_family_set8(0, 0x21, 0x66);
    pstyle_restore_family(0);
    CHECK(memcmp(fam, &rom_fam[0], PS_FAMILY_SIZE) == 0, "clean family restore returns the full ROM record");

    seed();
    pstyle_family_copy_rom(0, 1);
    fam[0x100] = (u8)(rom_fam[0x100] ^ 0xffu);            /* foreign byte in a copied, not individually edited byte */
    pstyle_restore_family(0);
    CHECK(fam[0x100] == (u8)(rom_fam[0x100] ^ 0xffu), "copied-family restore leaves a foreign byte untouched");
    CHECK(memcmp(fam + 0x101, &rom_fam[0x101], PS_FAMILY_SIZE - 0x101) == 0, "copied-family restore returns the other bytes");
    pstyle_restore_family(0);
    CHECK(fam[0x100] == (u8)(rom_fam[0x100] ^ 0xffu), "restored family releases ownership of a foreign byte");
    CHECK(sizeof fam_mine + sizeof fam_touch + sizeof fam_src <= 1800u, "family ownership state stays under 1.8 KiB");

    /* L.Monochrome D: A/C/D records are distinct per row and all owned for restore */
    seed();
    CHECK(mg_lmonod_install() == 0 && mg_lmonod_active(), "monograin installs L.Monochrome D records");
    {
        u32 b = PS_DESC_TABLE + 0x18u * 0x2au;
        u32 a = p_peek32(b + 4), c = p_peek32(b + 12), d = p_peek32(b + 16);
        CHECK(c == (u32)lmonod_rec[1] && d == (u32)lmonod_rec[2] && a != c && c != d && a != d,
              "monograin C/D point at their distinct records and stay tracked");
        CHECK(!pstyle_row_is_rom(0x2au) && !pstyle_row_is_rom(0x2bu) && !pstyle_row_is_rom(0x2cu),
              "monograin changes all stills C/D rows");
    }
    mg_lmonod_remove();
    CHECK(pstyle_row_is_rom(0x29u) && pstyle_row_is_rom(0x2au) && pstyle_row_is_rom(0x2bu) && pstyle_row_is_rom(0x2cu),
          "monograin remove restores every A/C/D pointer to ROM");
    /* a foreign writer replacing a tracked C pointer is left untouched by restore */
    CHECK(mg_lmonod_install() == 0, "monograin installs again after clean restore");
    p_poke32(PS_DESC_TABLE + 0x18u * 0x2au + 12u, 0x12345678u);
    mg_lmonod_remove();
    CHECK(p_peek32(PS_DESC_TABLE + 0x18u * 0x2au + 12u) == 0x12345678u &&
          p_peek32(PS_DESC_TABLE + 0x18u * 0x2au + 4u) == rom_desc[0x2a * 6 + 1] &&
          p_peek32(PS_DESC_TABLE + 0x18u * 0x2au + 16u) == rom_desc[0x2a * 6 + 4],
          "monograin restore keeps a foreign C pointer and restores owned A/D slots");
    if (!fails) printf("PASS pstyle\n");
    return fails ? 1 : 0;
}
