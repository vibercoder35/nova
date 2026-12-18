/* host harness: cube_convert(path, clip, work_len) -> rc on stdout, table bytes to outfile when rc == 0.
 * Build: cc -O2 -w -DCUBE_HOST -Isrc -o host_cube_fix host_cube_fix.c src/cube.c */
#include <stdio.h>
#include <stdlib.h>
#include "cube.h"
static FILE *f; static const char *fn;
int p_fopen(const char *p) { (void)p; f = fopen(fn, "rb"); return f ? 0 : -1; }
int p_fread(void *d, u32 n) { return (int)fread(d, 1, n, f); }
int p_fsize(void) { long c = ftell(f); fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, c, SEEK_SET); return (int)n; }
void p_fclose(void) { fclose(f); }
int p_fseek(u32 off) { return fseek(f, (long)off, SEEK_SET) ? -1 : 0; }
int fs_get_volume(int d, void **v) { (void)d; (void)v; return -1; }
int fs_find(void *v, void *s, int *h, void *a, int *fo, unsigned l, int *h2) { (void)v; (void)s; (void)h; (void)a; (void)fo; (void)l; (void)h2; return -1; }
int fs_find_close(int a, int b) { (void)a; (void)b; return 0; }
static unsigned char work[CUBE_WORK_SIZE + 64];
static unsigned char t[CUBE_TABLE_BYTES];
int main(int argc, char **argv)
{
    if (argc < 5) return 2;
    fn = argv[1]; int clip = atoi(argv[2]); unsigned long wl = strtoul(argv[3], 0, 0);
    if (wl > sizeof work) wl = sizeof work;
    int rc = cube_convert("x", t, clip, work, (u32)wl, 0);
    printf("%d\n", rc);
    if (rc == CUBE_OK) { FILE *o = fopen(argv[4], "wb"); if (!o) return 2; fwrite(t, 1, CUBE_TABLE_BYTES, o); fclose(o); }
    return 0;
}
