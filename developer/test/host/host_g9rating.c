/* Host test for g9_rating.c: DCF path builder and XMP rating get/set parser. Built with -DG9R_HOST. */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "../src/g9_rating.c"

static u8 file[4096]; static u32 flen, rpos, wpos;
int p_fopen(const char *p) { (void)p; rpos = 0; return flen ? 0 : -1; }
int p_fread(void *d, u32 n) { if (rpos >= flen) return 0; u32 k = flen - rpos < n ? flen - rpos : n; memcpy(d, file + rpos, k); rpos += k; return (int)k; }
void p_fclose(void) {}
int p_file_write(const char *p, const void *b, u32 n) { (void)p; (void)b; return (int)n; }
void *p_memset(void *d, int c, u32 n) { return memset(d, c, n); }
int g9r_io_open_rw(const char *p) { (void)p; wpos = 0; return 0; }
int g9r_io_seek(u32 off) { if (off > flen) return -1; wpos = off; return 0; }
int g9r_io_write(const void *src, u32 len) { if (wpos + len > sizeof file) return -1; memcpy(file + wpos, src, len); wpos += len; if (wpos > flen) flen = wpos; return (int)len; }
void g9r_io_close(void) {}
u32 g9r_last_shot_id(void) { return 0; }
int g9r_current_path(char *d, u32 c) { (void)d; (void)c; return -1; }
u8 p_peek8(u32 a) { (void)a; return 0; }
u32 p_peek32(u32 a) { (void)a; return 0; }
u32 p_ticks(void) { return 0; }
int p_recording(void) { return 0; }
int p_plain_shooting(void) { return 1; }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
static u32 make_jpeg(int attr, int rating)
{
    u32 p = 0; char pay[180];
    file[p++] = 0xFF; file[p++] = 0xD8;
    if (attr) snprintf(pay, sizeof pay, "<rdf:Description xmp:Rating=\"%d\"/>", rating);
    else snprintf(pay, sizeof pay, "<rdf:Description><xmp:Rating>%d</xmp:Rating></rdf:Description>", rating);
    u32 pl = (u32)strlen(pay), L = 2 + XMP_NS_LEN + pl;
    file[p++] = 0xFF; file[p++] = 0xE1; file[p++] = (u8)(L >> 8); file[p++] = (u8)L;
    memcpy(file + p, XMP_NS, XMP_NS_LEN); p += XMP_NS_LEN;
    memcpy(file + p, pay, pl); p += pl;
    file[p++] = 0xFF; file[p++] = 0xDA; file[p++] = 0; file[p++] = 2;
    flen = p; rpos = wpos = 0;
    return p;
}
int main(void)
{
    static u8 work[G9R_WORK_MIN + 16];
    char path[64]; u32 n = G9R_WORK_MIN + 16;
    int r = g9_rating_dcf_path(path, sizeof path, 183, "_PANA", 495, "JPG");
    CHECK(r > 0 && strcmp(path, "A:\\DCIM\\183_PANA\\P1830495.JPG") == 0, "dcf path format");
    CHECK(g9_rating_dcf_path(path, sizeof path, 99, "_PANA", 495, "JPG") == G9R_E_ARG, "dcf rejects folder < 100");
    CHECK(g9_rating_dcf_path(path, sizeof path, 183, "_PANA", 10000, "JPG") == G9R_E_ARG, "dcf rejects file > 9999");

    make_jpeg(0, 3);
    CHECK(g9_rating_get("a:\\x.JPG", work, n) == 3, "reads the element-form XMP rating");
    CHECK(g9_rating_set("a:\\x.JPG", 5, work, n) == 0 && g9_rating_get("a:\\x.JPG", work, n) == 5,
          "updates the XMP rating digit in place and verifies it");
    make_jpeg(1, 4);
    CHECK(g9_rating_get("a:\\x.JPG", work, n) == 4, "reads the attribute-form XMP rating");
    flen = 3;
    CHECK(g9_rating_get("a:\\x.JPG", work, n) < 0, "rejects a truncated JPEG");
    if (!fails) printf("PASS g9rating\n");
    return fails ? 1 : 0;
}
