/* unhook.h -- b18: put the firmware back before a (new) NOVA is loaded over an old one.  Version-independent
 * (extract_addrs.py / mkv13.py skip it); used by the card dispatcher (fwdisp.c) and by the payload / PC entry (fw.c).
 *
 * The power switch does not clear RAM: every patch NOVA made in the firmware image (program, postboot1/2/5) survives a
 * power-switch restart while NOVA's task does not, and the firmware's tasks keep branching into NOVA's old code (swap
 * funnel 0x964408, visibility applier 0x2b583c, key hook 0x1651da, UI task, touch, image processing, ...). The next load
 * overwrites that code with a different build (or the same build at another address) -> crash; and fw_ready() saw a
 * branch instead of the funnel's original bytes.  uh_run() undoes it, while the old code is still intact:
 *   1. the run-time journal (builds >= b18, at NJ_AT, outside every NOVA image): every p_code_patch / p_poke* into the
 *      surviving image ranges, with the original and NOVA's bytes; replayed newest first, an entry only when the site
 *      still holds exactly NOVA's bytes (anything else changed it since: left alone);
 *   2. the static table generated from the sources (tools/mksites.py -> unhook_tab.inc), which also covers builds
 *      without a journal (b17 and older, the PC-loaded NOVA.BIN): every known site that differs from the firmware
 *      image is restored to it (program code / rodata never change on their own; SD-loader sites are excluded).
 * Nothing is touched while the journal names a NOVA task that is alive (card re-inserted while NOVA runs).
 * Each site: one aligned word store (or the two halfwords high one first, as p_code_patch) under the firmware's
 * global interrupt lock (0x31ccc / 0x31d60, ARM, byte-identical in v1.2 and v1.3), then D-cache clean to PoU of its
 * line(s) and I-cache + branch predictor invalidate on all cores (inner shareable). */
#pragma once
#include <unhook_tab.inc>                 /* out/gen when the build generated it (build.sh -Iout/gen); else the committed src copy */
#define NJ_AT     0x0090a800u            /* b25: journal 0x90a800..0x90ff00 (927 entries; the dispatcher stub moved to 0x90ff00). b24 had
                                            0x90a000..0x90f800 (~940), b21-b23 0x906000 (~1620); b18/b19 had 254 at 0x90e000 and could
                                            overflow with a theme applied, dropping later feature patches. All still replayed. */
#define NJ_END    0x0090ff00u
#define NJ_AT_B24 0x0090a000u
#define NJ_AT_B18 0x0090e000u            /* the b18/b19 journal (same layout, 254 entries): still replayed after a warm restart */
#define NJ_MAGIC  0x314a564eu            /* 'NVJ1' */
typedef struct { unsigned int addr; unsigned char len, code, r0, r1; unsigned char orig[8], mine[8]; } nj_ent;
typedef struct { unsigned int magic, inv, n, tcb, task_fn, overflow, gen, rsv; nj_ent e[]; } nj_hdr;
#define NJ_CAP    ((NJ_END - NJ_AT - 32u) / 24u)
static inline int uh_persistent(unsigned int a)       /* image ranges that survive the power switch */
{
    return (a >= 0x20000u && a < 0x7d0000u) || (a >= 0x920000u && a < 0x1320000u) || (a >= 0x1360000u && a < 0x1500000u);
}
static inline int uh_nova_ptr_site(unsigned int a, unsigned int v)   /* a firmware RAM word (outside NOVA) holding a pointer into NOVA */
{
    return v >= 0x7d0000u && v < 0x920000u && a >= 0x01000000u && a < 0x08000000u;
}
static inline unsigned int uh_rd(unsigned int a)    /* halfword reads: sites may be 2-aligned, alignment faults may be on */
{
    return *(volatile const unsigned short *)a | (unsigned int)*(volatile const unsigned short *)(a + 2) << 16;
}
/* Journal entry range test: valid non-zero length up to 8 bytes, persistent RAM only, never into NOVA's image.
 * Written without a + n overflow: a is bounded before the end address is formed. */
static inline int uh_ent_range_ok(unsigned int a, unsigned int n)
{
    if (n == 0 || n > 8 || a < 0x20000u || a > 0x08000000u - n) return 0;
    unsigned int ae = a + n;
    if (ae > 0x7d0000u && a < 0x920000u) return 0;
    return 1;
}
__attribute__((noinline)) static void uh_write(unsigned int a, const unsigned char *b, unsigned int n)
{
#ifdef UNHOOK_HOST
    for (unsigned int i = 0; i < n; i++) ((volatile unsigned char *)a)[i] = b[i];
#else
    unsigned int st = ((unsigned int (*)(void))0x31cccu)();
    if (n == 4 && !(a & 3)) *(volatile unsigned int *)a = b[0] | b[1] << 8 | b[2] << 16 | (unsigned int)b[3] << 24;
    else if (n == 4 && !(a & 1)) { ((volatile unsigned short *)a)[1] = (unsigned short)(b[2] | b[3] << 8); ((volatile unsigned short *)a)[0] = (unsigned short)(b[0] | b[1] << 8); }
    else for (unsigned int i = 0; i < n; i++) ((volatile unsigned char *)a)[i] = b[i];
    ((void (*)(unsigned int))0x31d60u)(st);
    for (unsigned int p = a & ~63u; p < a + n; p += 64) __asm__ volatile("mcr p15, 0, %0, c7, c11, 1" :: "r"(p) : "memory");
    __asm__ volatile("dsb\n movs r0, #0\n mcr p15, 0, r0, c7, c1, 0\n mcr p15, 0, r0, c7, c1, 6\n dsb\n isb" ::: "r0", "memory");
#endif
}
static inline int uh_nova(unsigned int w)            /* w points into NOVA (FAR .. image): a pointer, or a Thumb-2 B.W / BL there */
{
    if (w >= 0x7d0000u && w < 0x920000u) return 1;
    unsigned int h1 = w & 0xffffu, h2 = w >> 16;
    if ((h1 & 0xf800u) != 0xf000u || (h2 & 0xd000u) != 0x9000u && (h2 & 0xd000u) != 0xd000u) return 0;
    return 1;                                         /* the caller adds the target test (needs the site address) */
}
static inline unsigned int uh_target(unsigned int a, unsigned int w)
{
    unsigned int h1 = w & 0xffffu, h2 = w >> 16, s = h1 >> 10 & 1, i1 = ~(h2 >> 13 ^ s) & 1, i2 = ~(h2 >> 11 ^ s) & 1;
    int off = (int)(s << 24 | i1 << 23 | i2 << 22 | (h1 & 0x3ffu) << 12 | (h2 & 0x7ffu) << 1); if (s) off -= 1 << 25;
    return a + 4 + (unsigned int)off;
}
static inline int uh_journal_valid(const volatile nj_hdr *j, unsigned int cap) { return j->magic == NJ_MAGIC && j->inv == ~NJ_MAGIC && j->n <= cap; }
static inline int uh_journal_alive(const volatile nj_hdr *j)  /* the journal's NOVA task still runs (same TCB test as fw.c task_alive) */
{
    unsigned int t = j->tcb;
    if (t < 0x01c00000u || t >= 0x02000000u || (t & 3)) return 0;
    return ((volatile const unsigned int *)t)[0] == 0x54485244u && ((volatile const unsigned int *)t)[0xd8 / 4] == j->task_fn && j->task_fn;
}
/* fw = 12 or 13 (fwid.h). Returns -1 (a live NOVA owns the journal: nothing done) or the number of sites restored;
 * the journal is invalidated (the caller starts a new one). */
/* replay one journal (newest first); -1 = its NOVA task is alive */
__attribute__((noinline)) static int uh_replay(volatile nj_hdr *j, unsigned int cap)
{
    int cnt = 0;
    if (!uh_journal_valid(j, cap)) return 0;
    if (uh_journal_alive(j)) return -1;
    for (unsigned int i = j->n; i-- > 0; ) {
        volatile nj_ent *e = &j->e[i]; unsigned int a = e->addr, n = e->len, k; unsigned char o[8];
        if (!uh_ent_range_ok(a, n)) continue;                         /* never into NOVA, no a + n wrap */
        for (k = 0; k < n && ((volatile unsigned char *)a)[k] == e->mine[k]; k++) ;
        if (k < n) continue;                                          /* not NOVA's bytes any more: leave it */
        for (k = 0; k < n && e->orig[k] == e->mine[k]; k++) ;
        if (k == n) continue;
        for (k = 0; k < n; k++) o[k] = e->orig[k];
        uh_write(a, o, n); cnt++;
    }
    j->magic = 0;
    return cnt;
}
__attribute__((noinline)) static int uh_run(int fw)
{
    int cnt = uh_replay((volatile nj_hdr *)NJ_AT, NJ_CAP);
    if (cnt < 0) return -1;
    static const unsigned int OLD[4] = { NJ_AT_B24, 0x00906000u, 0x00904000u, NJ_AT_B18 };   /* b24, b21-b23, b20, b18/b19 journals
                                                                          (all ended at 0x90f800) */
    for (int k = 0; k < 4; k++) { int c2 = uh_replay((volatile nj_hdr *)OLD[k], (0x0090f800u - OLD[k] - 32u) / 24u); if (c2 < 0) return -1; cnt += c2; }
    for (unsigned int i = 0; i < UNHOOK_N; i++) {
        const unsigned char *q = &UNHOOK_A3[3 * i];
        unsigned int a = (q[0] | q[1] << 8 | (unsigned int)q[2] << 16) << 1, o = UNHOOK_O[i];
        if (fw == 13) { a += 4 * (int)UNHOOK_D13[i]; for (unsigned int x = 0; x < UNHOOK_NX; x++) if (UNHOOK_X13[2 * x] == i) o = UNHOOK_X13[2 * x + 1]; }
        else if (fw != 12) return cnt;
        unsigned int w = uh_rd(a);
        if (w == o) continue;
        if (a >= 0x920000u && !(w >= 0x7d0000u && w < 0x920000u) && !(uh_nova(w) && uh_target(a, w) - 0x7d0000u < 0x150000u)) continue;
                                                                          /* postboot ranges: may not be loaded yet at a cold
                                                                             boot -> only a word that clearly is NOVA's hook */
        { unsigned char b[4] = { (unsigned char)o, (unsigned char)(o >> 8), (unsigned char)(o >> 16), (unsigned char)(o >> 24) }; uh_write(a, b, 4); cnt++; }
    }
    return cnt;
}
