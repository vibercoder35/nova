/* host test for unhook.h journal entry range checks (no overflow at 32-bit boundaries). */
#include <stdio.h>
#define UNHOOK_HOST 1
#include "unhook.h"
static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    CHECK(uh_ent_range_ok(0x20000u, 1), "first persistent byte accepted");
    CHECK(uh_ent_range_ok(0x7cfffeu, 2), "end just before NOVA accepted");
    CHECK(!uh_ent_range_ok(0x7cffffu, 2), "crossing into NOVA rejected");
    CHECK(!uh_ent_range_ok(0x7cfffeu, 3), "ending inside NOVA rejected");
    CHECK(!uh_ent_range_ok(0x91ffffu, 1), "last NOVA byte rejected");
    CHECK(uh_ent_range_ok(0x920000u, 4), "first postboot byte accepted");
    CHECK(uh_ent_range_ok(0x07fffffcu, 4), "end at 0x08000000 accepted");
    CHECK(!uh_ent_range_ok(0x07fffffdu, 4), "crossing 0x08000000 rejected");
    CHECK(!uh_ent_range_ok(0x08000000u, 1), "start at 0x08000000 rejected");
    CHECK(!uh_ent_range_ok(0xffffffffu, 1), "0xffffffff does not wrap into range");
    CHECK(!uh_ent_range_ok(0xfffffffeu, 8), "large address plus length does not wrap");
    CHECK(!uh_ent_range_ok(0x40000u, 0) && !uh_ent_range_ok(0x40000u, 9), "length 0 and >8 rejected");
    CHECK(!uh_ent_range_ok(0x1ffffu, 1), "byte below 0x20000 rejected");
    if (!fails) printf("PASS unhook\n");
    return fails ? 1 : 0;
}
