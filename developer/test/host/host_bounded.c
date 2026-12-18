/* host tests for bounded.h: checked string append, GXL saturation range, LUT group clamp. */
#include <stdio.h>
#include <string.h>
#include "bounded.h"
static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    char b[80]; char *end = b + sizeof b;
    memset(b, 'X', sizeof b); b[0] = 0;
    char *p = s_cat_b(b, end, "Open gate");
    CHECK(strcmp(b, "Open gate") == 0 && p == b + 9, "s_cat_b appends");
    p = s_cat_b(p, end, ", 4K 24p");
    p = s_cat_b(p, end, ", Hidden quality");
    p = s_cat_b(p, end, ", Synchro Scan");
    p = s_cat_b(p, end, ": not restored (camera not set for it)");
    CHECK(strlen(b) == sizeof b - 1 && b[sizeof b - 1] == 0, "s_cat_b truncates at end and keeps NUL");
    CHECK(strncmp(b, "Open gate, 4K 24p, Hidden quality, Synchro Scan", 47) == 0, "s_cat_b keeps the start of a long note");
    CHECK(p == end - 1, "s_cat_b returns the NUL position");
    char c[4]; memset(c, 'Z', sizeof c); c[0] = 0;
    CHECK(s_cat_b(c, c + sizeof c, "abcdef") == c + 3 && strcmp(c, "abc") == 0, "s_cat_b handles small buffers");
    char e[1]; e[0] = 'Q';
    CHECK(s_cat_b(e, e + 1, "abc") == e && e[0] == 0, "s_cat_b empty capacity writes only NUL");
    { char note[80]; const char *en[4] = {"Open gate", "4K 24p", "Hidden quality", "Synchro Scan"};
      CHECK(join_boot_note(note, sizeof note, en, 4, ": not restored (camera not set for it)") == 4,
            "join_boot_note counts all four English items");
      CHECK(strlen(note) == sizeof note - 1 && note[sizeof note - 1] == 0,
            "join_boot_note keeps the 80-byte note NUL-terminated");
      CHECK(strncmp(note, "Open gate, 4K 24p, Hidden quality, Synchro Scan", 47) == 0,
            "join_boot_note keeps the item order");
      const char *tr[4] = {"Offene Gatterfunktion", "4K 24 Bilder pro Sekunde", "Verborgene Bildqualitaet", "Synchronisierter Verschluss"};
      CHECK(join_boot_note(note, sizeof note, tr, 4, ": nicht wiederhergestellt (Kamera nicht darauf eingestellt)") == 4,
            "join_boot_note handles long translations");
      CHECK(strlen(note) == sizeof note - 1 && note[sizeof note - 1] == 0,
            "join_boot_note truncates long translations safely");
      const char *some[4] = {0, "4K 24p", 0, "Synchro Scan"};
      join_boot_note(note, sizeof note, some, 4, ": not restored");
      CHECK(strcmp(note, "4K 24p, Synchro Scan: not restored") == 0, "join_boot_note skips missing items");
      const char *none[4] = {0, 0, 0, 0};
      note[0] = 'X';
      CHECK(join_boot_note(note, sizeof note, none, 4, "suffix") == 0 && note[0] == 0,
            "join_boot_note writes an empty note when nothing failed");
      char tiny[4]; memset(tiny, 'Y', sizeof tiny);
      join_boot_note(tiny, sizeof tiny, en, 4, "x");
      CHECK(strlen(tiny) == 3 && tiny[3] == 0, "join_boot_note handles a tiny buffer");
    }
    CHECK(gxl_sat_ok(0) && gxl_sat_ok(100) && gxl_sat_ok(300), "gxl_sat_ok accepts 0..300");
    CHECK(!gxl_sat_ok(-1) && !gxl_sat_ok(-32768) && !gxl_sat_ok(301), "gxl_sat_ok rejects negative and >300");
    CHECK(lut_group_safe(0, 12) == 0 && lut_group_safe(11, 12) == 11 && lut_group_safe(12, 12) == 0 && lut_group_safe(255, 12) == 0,
          "lut_group_safe clamps unknown groups to 0");
    if (!fails) printf("PASS bounded\n");
    return fails ? 1 : 0;
}
