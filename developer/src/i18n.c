/* i18n.c -- NOVA's languages (phase 4).
 *
 * Strings: NOVA keeps its English text in the code (the fallback: no file = English). The id of a string is the 32-bit
 * FNV-1a hash of its English UTF-8 bytes (gen/mkstrings.py computes the same). tr(english) hashes the text it is about to
 * draw and looks the id up in the current language's table; gfx.c and s9menu.c call it in every text primitive, so item
 * tables, choices, titles, toasts and help lines need no changes. A string that is not in the table (numbers, film names,
 * file names, a text changed since it was translated) is drawn as it is.
 * Card file a:\NOVALANG.BIN (gen/mklang.py from lang/<code>.txt): a directory and one block per language; only the block of
 * the current language is read, into the free RAM between NOVA's image and the warm-restart journal at 0x90a800 (no fixed buffer: the payload build
 * has ~48 KiB more there than NOVA.BIN). A block = the sorted id table + UTF-8 texts + glyph packs for the letters the
 * language needs that the built-in fonts do not have (Cyrillic, Greek), one pack per text font (FONTS[] order).
 * Language: cfg.lang 0 = follow the camera (its language byte 0x3c64e70, mapped in CAM[]), else LANGS[cfg.lang]. */
#include "i18n.h"
#include "feat.h"
#include "gfx.h"
#include "natmenu.h"
typedef struct { const char *code, *name, *ename; } lang_t;
/* fixed list: cfg.lang indexes it (stable in NOVA.CFG whatever the card file holds); 0 = Auto */
static const lang_t LANGS[] = { {"", "Auto (camera)", "Auto (camera)"}, {"en", "English", "English"}, {"it", "Italiano", "Italian"}, {"de", "Deutsch", "German"},
    {"fr", "Fran\xc3\xa7" "ais", "French"}, {"es", "Espa\xc3\xb1ol", "Spanish"}, {"pt", "Portugu\xc3\xaas", "Portuguese"}, {"nl", "Nederlands", "Dutch"},
    {"sv", "Svenska", "Swedish"}, {"da", "Dansk", "Danish"}, {"nb", "Norsk", "Norwegian"}, {"fi", "Suomi", "Finnish"}, {"pl", "Polski", "Polish"},
    {"cs", "\xc4\x8c" "e\xc5\xa1tina", "Czech"}, {"hu", "Magyar", "Hungarian"}, {"ro", "Rom\xc3\xa2n\xc4\x83", "Romanian"}, {"tr", "T\xc3\xbcrk\xc3\xa7" "e", "Turkish"},
    {"ru", "\xd0\xa0\xd1\x83\xd1\x81\xd1\x81\xd0\xba\xd0\xb8\xd0\xb9", "Russian"}, {"uk", "\xd0\xa3\xd0\xba\xd1\x80\xd0\xb0\xd1\x97\xd0\xbd\xd1\x81\xd1\x8c\xd0\xba\xd0\xb0", "Ukrainian"},
    {"el", "\xce\x95\xce\xbb\xce\xbb\xce\xb7\xce\xbd\xce\xb9\xce\xba\xce\xac", "Greek"} };
#define NL (int)(sizeof LANGS / sizeof LANGS[0])
/* camera language index (Setup > Language, 28 values; read from the firmware's string tables, see README) -> LANGS[] */
static const signed char CAM[28] = { 1, 1, 3, 4, 5, 2, 1, 1, 17, 12, 13, 14, 7, 1, 1, 16, 6, 6, 1, 1, 4, 11, 9, 8, 19, 1, 1, 15 };
/* 0 ja 1 en 2 de 3 fr 4 es 5 it 6/7 zh 8 ru 9 pl 10 cs 11 hu 12 nl 13 th 14 ko 15 tr 16 pt 17 pt-BR 18 ar 19 fa 20 fr-CA 21 fi
 * 22 da 23 sv 24 el 25 vi 26 hi 27 ro; no firmware language for Norwegian and Ukrainian (choose them by hand) */
static u32 fnv(const char *s) { u32 h = 0x811c9dc5u; while (*s) h = (h ^ (u8)*s++) * 0x01000193u; return h; }
typedef struct { u32 id, off; } ent_t;
typedef struct { u32 n, blob; const u16 *cp; const glyph *g; const u8 *data; } pack_t;
static const ent_t *ents; static u32 nents; static const char *pool; static pack_t packs[I18N_NFONTS];
static int loaded = 1;                                  /* LANGS index of what is in RAM: 1 = English (nothing loaded) */
static int want_last = -1; static u32 gen_no = 1, retry_t;
#define I18N_RETRY_MS 2000u
volatile u32 i18n_stats[6];                             /* loads, load failures (no file / no block / too big), strings, arena bytes, block bytes, lookups */
int i18n_lang(void) { return loaded; }
u32 i18n_generation(void) { return gen_no; }
const char *tr(const char *en)
{
    if (!nents || !en || !*en) return en;
    u32 h = fnv(en), lo = 0, hi = nents;
    while (lo < hi) { u32 m = (lo + hi) >> 1; u32 v = ents[m].id; if (v == h) return pool + ents[m].off; if (v < h) lo = m + 1; else hi = m; }
    return en;
}
/* glyph packs: FONTS[i] is the font whose letters pack i extends (identified by its glyph table: the F_SMALL-style aliases share it) */
extern const font F_XS, F_SM, F_MD, F_MDB, F_LG, F_ROW, F_XL, F_S9L;
static const glyph *font_key(int i) { static const font *const F[I18N_NFONTS] = { &F_XS, &F_SM, &F_MD, &F_MDB, &F_LG, &F_ROW, &F_XL, &F_S9L }; return F[i]->g; }
const glyph *i18n_glyph(const font *f, unsigned cp, const u8 **blob)
{
    if (cp < 0x100) return 0;
    if (f->g == F_XL.g && !packs[6].n) f = &F_LG;                     /* b25: no F_XL pack (mklang): the F_LG letter instead */
    if (f->g == F_MDB.g && !packs[3].n) f = &F_MD;                    /* rc1: no F_MDB pack (mklang): the F_MD letter (same 20 px) */
    for (int i = 0; i < I18N_NFONTS; i++) {
        const pack_t *p = &packs[i]; if (!p->n || font_key(i) != f->g) continue;
        u32 lo = 0, hi = p->n;
        while (lo < hi) { u32 m = (lo + hi) >> 1; if (p->cp[m] == cp) { *blob = p->data; return &p->g[m]; } if (p->cp[m] < cp) lo = m + 1; else hi = m; }
        return 0;
    }
    return 0;
}
/* ---- loading ---- */
static const char LANG_PATH[] = "a:\\NOVALANG.BIN";
#ifdef __arm__
extern char _end[];
#define I18N_ARENA_END 0x0090a800u   /* b25: up to the warm-restart journal (unhook.h NJ_AT). Until b24 it ran to 0x90f800 and a
                                        large block (ru, 74 KB) overwrote the journal at 0x90a000 */
static u8 *arena(u32 *len) { u32 a = ((u32)_end + 63) & ~63u; *len = I18N_ARENA_END > a ? I18N_ARENA_END - a : 0; return (u8 *)a; }
#else
static u8 sim_arena[160 * 1024] __attribute__((aligned(64)));      /* PC simulator: the payload's free RAM, roughly */
static u8 *arena(u32 *len) { *len = sizeof sim_arena; return sim_arena; }
#endif
static u32 rd32(const u8 *p) { return (u32)p[0] | (u32)p[1] << 8 | (u32)p[2] << 16 | (u32)p[3] << 24; }
/* The text pool is a sequence of NUL-terminated UTF-8 strings. Validate the complete pool once; an entry offset
 * must then point to a non-continuation byte, which guarantees it is a character boundary of a valid string. */
static int utf8_pool_ok(const u8 *p, u32 n)
{
    u32 i = 0;
    while (i < n) {
        u8 c = p[i];
        if (c < 0x80) { i++; continue; }
        u32 need; u8 lo = 0x80, hi = 0xbf;
        if (c >= 0xc2 && c <= 0xdf) need = 1;
        else if (c == 0xe0) { need = 2; lo = 0xa0; }
        else if ((c >= 0xe1 && c <= 0xec) || (c >= 0xee && c <= 0xef)) need = 2;
        else if (c == 0xed) { need = 2; hi = 0x9f; }
        else if (c == 0xf0) { need = 3; lo = 0x90; }
        else if (c >= 0xf1 && c <= 0xf3) need = 3;
        else if (c == 0xf4) { need = 3; hi = 0x8f; }
        else return 0;
        if (i + need >= n) return 0;
        if (p[i + 1] < lo || p[i + 1] > hi) return 0;
        for (u32 k = 2; k <= need; k++) if (p[i + k] < 0x80 || p[i + k] > 0xbf) return 0;
        i += need + 1;
    }
    return 1;
}
/* Check one glyph pack against its declared blob size: code points sorted, every glyph at a valid offset,
 * and the 4-bit RLE stream fills exactly w*h pixels (a run must not overshoot the glyph box). */
static int pack_glyphs_ok(const pack_t *p, u32 blob_len)
{
    if (!p->data || !p->g || !p->cp) return 0;
    for (u32 i = 1; i < p->n; i++) if (p->cp[i - 1] >= p->cp[i]) return 0;
    for (u32 i = 0; i < p->n; i++) {
        const glyph *g = &p->g[i];
        if (g->off > blob_len) return 0;
        if (!g->w || !g->h) continue;
        u32 need = (u32)g->w * (u32)g->h, got = 0;
        const u8 *q = p->data + g->off, *end = p->data + blob_len;
        while (got < need) {
            if (q >= end) return 0;
            u8 b = *q++;
            u32 run = (b & 0x80) ? (u32)(b & 0x7f) + 1u : (u32)(b >> 4) + 1u;
            if (run > need - got) return 0;
            got += run;
        }
    }
    return 1;
}
static void unload(void) { nents = 0; ents = 0; pool = 0; for (int i = 0; i < I18N_NFONTS; i++) packs[i].n = 0; loaded = 1; }
static int __attribute__((minsize)) load(int li)       /* 0 = ok; English needs nothing; minsize: the image is tight */
{
    int old = loaded; unload();
    if (li <= 1) { if (old != 1) gen_no++; return 0; }
    u8 hd[8]; if (p_fopen(LANG_PATH)) { i18n_stats[1]++; return -1; }
    int r = -2; u32 al; u8 *A = arena(&al);
    if (p_fread(hd, 8) == 8 && hd[0] == 'N' && hd[1] == 'L' && hd[2] == 'N' && hd[3] == 'G') {
        u32 n = hd[6] | hd[7] << 8, off = 0, size = 0; u8 d[I18N_DIRENT];
        for (u32 i = 0; i < n && i < 64; i++) { if (p_fread(d, I18N_DIRENT) != I18N_DIRENT) break;
            const char *c = LANGS[li].code; if (d[0] == (u8)c[0] && d[1] == (u8)c[1] && d[2] == 0) { off = rd32(d + 4); size = rd32(d + 8); } }
        if (!off) r = -3;
        else if (size > al || size < 16) r = -4;            /* does not fit the free RAM (NOVA.BIN builds have less than the payload) */
        else if (p_fseek(off) == 0 && p_fread(A, size) == (int)size && A[0] == 'L' && A[1] == 'B' && A[2] == 'L' && A[3] == 'K') {
            /* Every count and offset of the block is checked against the bytes left as it is used (so nothing can
             * overflow). A damaged or edited block is refused (-5) before any pointer is stored: tr() / i18n_glyph()
             * only ever see a fully validated block. Header words, entry offsets and pack headers are 4-byte aligned
             * by the block layout, so they are read as words (little-endian, like rd32). */
            const u32 *w = (const u32 *)(const void *)A;
            u32 ns = w[1], np = w[2], sb = w[3], rem = size - 16u;
            int bad = np > I18N_NFONTS || ns > rem / 8u;
            const u8 *q = A + 16;
            if (!bad) {
                const u8 *pp = q + ns * 8u; u32 left = rem - ns * 8u, pal = 0;
                if (sb > left || (pal = (sb + 3u) & ~3u) > left) bad = 1;
                else {
                    if (ns) {                                  /* entries must point to NUL-terminated UTF-8 strings */
                        u32 last = sb;
                        while (last && pp[last - 1]) last--;   /* index after the last NUL inside the pool */
                        if (!utf8_pool_ok(pp, sb)) last = 0;
                        const u32 *ew = (const u32 *)(const void *)q;
                        for (u32 m = 0; last && m < ns; m++) {
                            u32 off = ew[2u * m + 1u];
                            if (off >= last) { last = 0; break; }
                            if (m && ew[2u * m] < ew[2u * (m - 1u)]) { last = 0; break; }   /* ids must be sorted */
                            if ((pp[off] & 0xc0u) == 0x80u) { last = 0; break; }             /* not a continuation byte */
                        }
                        if (!last) bad = 1;
                    }
                    if (!bad) { q = pp + pal; rem = left - pal; }
                }
                for (u32 i = 0; i < np && !bad; i++) {
                    if (rem < 8u) { bad = 1; break; }
                    const u32 *pw = (const u32 *)(const void *)q;
                    u32 n = pw[0], blob = pw[1], ca = 0, bl;
                    q += 8u; rem -= 8u;
                    if (n > rem / 2u || (ca = (n * 2u + 3u) & ~3u) > rem || n > (rem - ca) / (u32)sizeof(glyph)) { bad = 1; break; }
                    pack_t *p = &packs[i]; p->n = n; p->blob = blob; p->cp = (const u16 *)(const void *)q;
                    q += ca; rem -= ca; p->g = (const glyph *)(const void *)q;
                    q += n * (u32)sizeof(glyph); rem -= n * (u32)sizeof(glyph);
                    if (blob > rem || (bl = (blob + 3u) & ~3u) > rem) { bad = 1; break; }
                    p->data = q; q += bl; rem -= bl;
                    if (!pack_glyphs_ok(p, blob)) { bad = 1; break; }
                }
            }
            if (!bad) {
                ents = (const ent_t *)(const void *)(A + 16); pool = (const char *)(const void *)(A + 16u + ns * 8u);
                nents = ns; loaded = li; i18n_stats[2] = ns; i18n_stats[4] = size; r = 0;
            } else { for (int i = 0; i < I18N_NFONTS; i++) packs[i].n = 0; ents = 0; pool = 0; r = -5; }
        }
    }
    p_fclose(); i18n_stats[3] = al;
    if (r) i18n_stats[1]++; else i18n_stats[0]++;
    if (!r || old != 1) gen_no++;   /* refresh caches on a language change, not on repeated failed retries in English */
    return r;
}
int i18n_wanted(void) { int l = cfg.lang; if (l > 0 && l < NL) return l; int cam = nm_language(); return cam >= 0 && cam < 28 ? CAM[cam] : 1; }   /* the camera language byte 0x3c64e70 (natmenu.c) */
int i18n_last_error;
__attribute__((minsize)) void i18n_tick(void)           /* NOVA's task: load the language when the wish changes (and retry a missing/corrupt file) */
{
    int w = i18n_wanted();
    u32 now = p_ticks();
    if (w == want_last) {
        if (!i18n_last_error) return;
        if (retry_t && (u32)(now - retry_t) < I18N_RETRY_MS) return;
        retry_t = now ? now : 1;
        i18n_last_error = load(w);
        if (!i18n_last_error) retry_t = 0;
        return;
    }
    want_last = w; i18n_last_error = load(w);
    retry_t = i18n_last_error ? (now ? now : 1) : 0;
    if (i18n_last_error && w > 1) feat_note(LANGS[w].ename, 3000);   /* the file / block is missing: English stays */
}
void i18n_init(void) { want_last = -1; i18n_tick(); }
/* ---- the "Language" row: Auto, English, then every language of the fixed list (native names; when the current fonts cannot
 * draw a name, e.g. Cyrillic while a Latin language is loaded, the English name is shown) ---- */
static int can_draw(const char *s)
{
    while (*s) { const u8 *p = (const u8 *)s; unsigned c = *p++;
        if (c >= 0xf0) {
            if (!p[0] || !p[1] || !p[2] || (p[0] & 0xc0) != 0x80 || (p[1] & 0xc0) != 0x80 || (p[2] & 0xc0) != 0x80) return 0;
            c = ((c & 7) << 18) | ((p[0] & 63) << 12) | ((p[1] & 63) << 6) | (p[2] & 63); p += 3;
        } else if (c >= 0xe0) {
            if (!p[0] || !p[1] || (p[0] & 0xc0) != 0x80 || (p[1] & 0xc0) != 0x80) return 0;
            c = ((c & 15) << 12) | ((p[0] & 63) << 6) | (p[1] & 63); p += 2;
        } else if (c >= 0xc0) {
            if (!p[0] || (p[0] & 0xc0) != 0x80) return 0;
            c = ((c & 31) << 6) | (p[0] & 63); p += 1;
        }
        s = (const char *)p; if (c < 0x180) continue;
        if (c >= 0x218 && c <= 0x21b) continue; const u8 *b; if (!i18n_glyph(&F_ROW, c, &b)) return 0; }
    return 1;
}
const char *i18n_lang_name(int i) { if (i < 0 || i >= NL) return "?"; return can_draw(LANGS[i].name) ? LANGS[i].name : LANGS[i].ename; }
int i18n_nlangs(void) { return NL; }
