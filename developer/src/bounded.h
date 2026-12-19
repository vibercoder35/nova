/* bounded.h -- small checked helpers for card/translation values and string appends. */
#pragma once
#include "plat.h"

/* Out of line: -O3 fully unrolls the byte loops at constant-capacity call sites.
 * This saves about 8.5 KiB in the test image; inline, it ends exactly on the 0x90a800 journal limit. */
/* Append s to d, never writing past end (end points one past the last usable byte). Returns the new end (NUL). */
static __attribute__((noinline)) char *s_cat_b(char *d, char *end, const char *s)
{
    if (!d || !end || d >= end) return d;
    while (d + 1 < end && *d) d++;
    while (d + 1 < end && *s) *d++ = *s++;
    *d = 0;
    return d;
}
/* Same with a byte capacity (includes the NUL). */
static inline char *s_cat_n(char *d, int cap, const char *s)
{
    if (!d || cap <= 0) return d;
    return s_cat_b(d, d + cap, s);
}
/* Join the non-empty failed boot items with ", " and append suffix, always NUL-terminated. Returns the item count. */
static inline int join_boot_note(char *buf, int cap, const char *const *items, int n, const char *suffix)
{
    if (!buf || cap <= 0) return 0;
    char *p = buf, *end = buf + cap; int k = 0;
    buf[0] = 0;
    for (int i = 0; i < n; i++) if (items[i] && items[i][0]) {
        if (k++) p = s_cat_b(p, end, ", ");
        p = s_cat_b(p, end, items[i]);
    }
    if (k) s_cat_b(p, end, suffix ? suffix : "");
    return k;
}
/* LOOKnn.GXL stores the saturation as s16 percent; tools/mklook.py writes 0..300. */
static inline int gxl_sat_ok(int sat) { return sat >= 0 && sat <= 300; }
/* A LUT group index must be inside LUT_GROUP[]; unknown values fall back to group 0. */
static inline unsigned lut_group_safe(unsigned g, unsigned n) { return g < n ? g : 0u; }
