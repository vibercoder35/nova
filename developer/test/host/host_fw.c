/* Host tests for fw.c: warm-restart journal reserve, IRQ-locked key/touch queue, and legacy hook ownership.
 * Includes fw.c in a -no-pie x86_64 test executable and maps the firmware addresses used by the tested helpers.
 * The irq_lock/irq_restore and dcache_clean function pointers in gx80.h are stubbed in mapped low memory. */
#include <stdio.h>
#include <stdint.h>
#include <sys/mman.h>
#include "plat.h"
static volatile u32 irq_locks, irq_restores;
#include "../src/fw.c"

void nv_store32(u32 a, u32 v) { *(volatile u32 *)a = v; }
void nv_icache_all(void) {}

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)

static void put_i386_inc(void *at, volatile u32 *counter, int inc)
{
    unsigned char *p = (unsigned char *)at;
    p[0] = 0xf3; p[1] = 0x0f; p[2] = 0x1e; p[3] = 0xfa; /* endbr64: required for an indirect call with CET IBT */
    if (inc) {
        uintptr_t a = (uintptr_t)counter;
        p[4] = 0x48; p[5] = 0xb8;                       /* mov rax, imm64 */
        for (int i = 0; i < 8; i++) p[6 + i] = (unsigned char)(a >> (8 * i));
        p[14] = 0xff; p[15] = 0x00;                     /* inc dword [rax] */
        p[16] = 0xc3;                                   /* ret */
    } else {
        p[4] = 0xc3;
    }
}
static void zero_bytes(volatile void *p, u32 n) { volatile u8 *b = (volatile u8 *)p; for (u32 i = 0; i < n; i++) b[i] = 0; }
static void copy_bytes(u8 *d, const u8 *s, u32 n) { for (u32 i = 0; i < n; i++) d[i] = s[i]; }
static int same_bytes(const u8 *a, const u8 *b, u32 n) { for (u32 i = 0; i < n; i++) if (a[i] != b[i]) return 0; return 1; }
static int same_str(const char *a, const char *b) { while (*a && *a == *b) { a++; b++; } return *a == *b; }

int main(void)
{
#if !defined(__x86_64__)
    printf("SKIP fw (x86_64-only host stubs)\n");
    return 0;
#else
    void *irq_page = mmap((void *)0x30000u, 0x2000u, PROT_READ | PROT_WRITE | PROT_EXEC,
                          MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *jpage = mmap((void *)0x900000u, 0x20000u, PROT_READ | PROT_WRITE,
                       MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *target = mmap((void *)0x200000u, 0x1000u, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *ippage = mmap((void *)0xe6000u, 0x2000u, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *touchpage = mmap((void *)(0x182408u & ~0xfffu), 0x2000u, PROT_READ | PROT_WRITE,
                           MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *dcache_page = mmap((void *)(0x43413cu & ~0xfffu), 0x1000u, PROT_READ | PROT_WRITE | PROT_EXEC,
                             MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *keypage = mmap((void *)(0x1651dau & ~0xfffu), 0x1000u, PROT_READ | PROT_WRITE,
                         MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *s2page = mmap((void *)0x1f5d000u, 0x2000u, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *cardpage = mmap((void *)0x1d78000u, 0x1000u, PROT_READ | PROT_WRITE,
                          MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *tickspage = mmap((void *)0x32000u, 0x2000u, PROT_READ | PROT_WRITE | PROT_EXEC,
                           MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    CHECK(irq_page != MAP_FAILED && jpage != MAP_FAILED && target != MAP_FAILED &&
          ippage != MAP_FAILED && touchpage != MAP_FAILED && dcache_page != MAP_FAILED && keypage != MAP_FAILED &&
          s2page != MAP_FAILED && cardpage != MAP_FAILED && tickspage != MAP_FAILED,
          "fw host mappings");
    if (irq_page == MAP_FAILED || jpage == MAP_FAILED || target == MAP_FAILED ||
        ippage == MAP_FAILED || touchpage == MAP_FAILED || dcache_page == MAP_FAILED || keypage == MAP_FAILED ||
        s2page == MAP_FAILED || cardpage == MAP_FAILED || tickspage == MAP_FAILED) return 1;
    put_i386_inc((void *)0x31cccu, &irq_locks, 1);
    put_i386_inc((void *)0x31d60u, &irq_restores, 1);
    { unsigned char *dc = (unsigned char *)dcache_page + (0x43413cu & 0xfffu);   /* dcache_clean() inside the mapped page */
      dc[0] = 0xf3; dc[1] = 0x0f; dc[2] = 0x1e; dc[3] = 0xfa;    /* endbr64 */
      dc[4] = 0xc3; }                                            /* ret */
    { unsigned char *t = (unsigned char *)tickspage + (0x325e9u & 0xfffu);   /* sys_ticks() (Thumb bit set): endbr64; mov eax,0x100000; ret */
      t[0] = 0xf3; t[1] = 0x0f; t[2] = 0x1e; t[3] = 0xfa; t[4] = 0xb8; t[5] = 0x00; t[6] = 0x00; t[7] = 0x10; t[8] = 0x00; t[9] = 0xc3; }

    /* open-stream file calls obey the recording/card gate before touching the firmware file system */
    g_stream_open = 1;
    *(volatile u8 *)(0x1f5d0c8u + 0x3d1u) = 1; *(volatile u8 *)0x1d78682u = 1;   /* recording, card present */
    CHECK(p_fread((void *)target, 4) == -1 && p_fseek(0) == -1 && p_fsize() == -1,
          "open-stream read/seek/size refuse while recording");
    *(volatile u8 *)(0x1f5d0c8u + 0x3d1u) = 0;
    CHECK(p_fread((void *)target, 4) == -1 && p_fseek(0) == -1 && p_fsize() == -1,
          "open-stream read/seek/size refuse during the post-recording quiet period");
    *(volatile u8 *)0x1d78682u = 0;                                               /* card removed */
    CHECK(nova_fs_ok() == 0 && g_stream_open == 0 && p_fread((void *)target, 4) == -1 && p_fsize() == -1,
          "card removal drops the open stream and blocks open-stream calls");

    /* q_push protects its slot write and head update with irq_lock/irq_restore */
    q_head = q_tail = 0; irq_locks = irq_restores = 0;
    q_push(42);
    CHECK(q_head == 1 && q_keys[0] == 42 && irq_locks == 1 && irq_restores == 1, "q_push stores one key under IRQ lock");
    for (u32 i = 0; i < QN; i++) q_push(100u + i);
    q_push(999u);
    CHECK(q_head == QN && q_keys[0] == 42 && irq_locks == irq_restores, "q_push drops the extra item when full");
    q_head = 40; q_tail = 39; q_push(77u);
    CHECK(q_head == 41 && q_keys[40 % QN] == 77u, "q_push wraps its ring index");

    /* journal reserve: data/pointer/theme entries stop at NJ_CAP-48; only code patches may use the reserve */
    nj_on = 1;
    volatile nj_hdr *j = (volatile nj_hdr *)NJ_AT;
    u8 b[4] = {0xaa, 0xbb, 0xcc, 0xdd};
    for (u32 i = 0; i < 0x1000; i++) ((volatile u8 *)target)[i] = (u8)(i * 7u + 3u);
    zero_bytes(j, 0x7000); j->n = NJ_CAP - 48; j->overflow = 0;
    nj_note(0x200000u, b, 4, 0);
    CHECK(j->n == NJ_CAP - 48 && j->overflow == 1, "journal data entry stops at the code reserve");
    zero_bytes(j, 0x7000); j->n = NJ_CAP - 48; j->overflow = 0;
    nj_note(0x200000u, b, 4, 2);
    CHECK(j->n == NJ_CAP - 48 && j->overflow == 1, "journal pointer entry stops at the code reserve");
    zero_bytes(j, 0x7000); j->n = NJ_CAP - 48; j->overflow = 0;
    nj_note(0x200000u, b, 4, 3);
    CHECK(j->n == NJ_CAP - 48 && j->overflow == 1, "journal theme entry stops at the code reserve");
    zero_bytes(j, 0x7000); j->n = NJ_CAP - 49; j->overflow = 0;
    nj_note(0x200000u, b, 4, 0);
    CHECK(j->n == NJ_CAP - 48 && j->overflow == 0, "journal accepts the last data entry below the reserve");
    zero_bytes(j, 0x7000); j->n = NJ_CAP - 48; j->overflow = 0;
    nj_note(0x200000u, b, 4, 1);
    CHECK(j->n == NJ_CAP - 47 && j->overflow == 0, "journal code patch uses the reserved region");
    zero_bytes(j, 0x7000); j->n = NJ_CAP - 1; j->overflow = 0;
    nj_note(0x200000u, b, 4, 1);
    CHECK(j->n == NJ_CAP && j->overflow == 0, "journal code patch accepts the last entry");
    nj_note(0x200000u + 0x100u, b, 4, 1);
    CHECK(j->n == NJ_CAP && j->overflow == 1, "journal rejects a code patch when completely full");
    nj_on = 0;

    /* mixed-width pokes over the same word share one journal entry and replay restores the original bytes */
    for (u32 i = 0; i < 16; i++) ((volatile u8 *)target)[i] = (u8)(0x80u + i);
    static const u8 word_orig[4] = {0x80, 0x81, 0x82, 0x83};
    zero_bytes(j, 0x7000); j->magic = NJ_MAGIC; j->inv = ~NJ_MAGIC; j->n = 0; j->overflow = 0;
    nj_on = 1;
    for (u32 i = 0; i < 64; i++) {
        p_poke8(0x200000u, (u8)(0x11u + i));
        p_poke16(0x200000u, (u16)(0x2200u + i));
        p_poke32(0x200000u, 0x44330000u + i);
        p_poke8(0x200001u, (u8)(0x55u + i));
    }
    nj_on = 0;
    CHECK(j->n == 1 && j->overflow == 0, "journal mixed-width pokes reuse one word entry");
    CHECK(j->e[0].addr == 0x200000u && j->e[0].len == 4 && same_bytes(j->e[0].orig, word_orig, 4) &&
          same_bytes(j->e[0].mine, (const u8 *)target, 4), "journal keeps the original bytes and latest NOVA bytes");
    CHECK(uh_replay((volatile nj_hdr *)NJ_AT, NJ_CAP) == 1 && same_bytes((const u8 *)target, word_orig, 4) && j->magic == 0,
          "journal replay restores the mixed-width word exactly");

    /* adjacent data words coalesce into 8-byte entries; rewrites inside them update only NOVA's bytes */
    for (u32 i = 0; i < 16; i++) ((volatile u8 *)target)[i] = (u8)(0x90u + i);
    zero_bytes(j, 0x7000); j->magic = NJ_MAGIC; j->inv = ~NJ_MAGIC; j->n = 0; j->overflow = 0;
    nj_on = 1;
    for (u32 i = 0; i < 200; i++) {
        p_poke32(0x200000u, 0x11110000u + i);
        p_poke32(0x200000u + 4u, 0x22220000u + i);
        p_poke32(0x200000u + 8u, 0x33330000u + i);
    }
    nj_on = 0;
    CHECK(j->n == 2 && j->overflow == 0, "adjacent journal words coalesce and stay bounded");
    CHECK(j->e[0].addr == 0x200000u && j->e[0].len == 8 && j->e[1].addr == 0x200000u + 8u && j->e[1].len == 4 &&
          j->e[0].orig[0] == 0x90u && j->e[0].orig[4] == 0x94u && j->e[0].orig[7] == 0x97u &&
          j->e[1].orig[0] == 0x98u, "coalesced entries keep original bytes");
    CHECK(uh_replay((volatile nj_hdr *)NJ_AT, NJ_CAP) == 2 && ((const u8 *)target)[0] == 0x90u &&
          ((const u8 *)target)[4] == 0x94u && ((const u8 *)target)[8] == 0x98u && ((const u8 *)target)[11] == 0x9bu &&
          j->magic == 0, "journal replay restores coalesced adjacent words exactly");

    /* sequential byte writes across 320 bytes use at most one 8-byte entry per 8 bytes */
    for (u32 i = 0; i < 336; i++) ((volatile u8 *)target)[i] = (u8)(0x40u + i);
    zero_bytes(j, 0x7000); j->magic = NJ_MAGIC; j->inv = ~NJ_MAGIC; j->n = 0; j->overflow = 0;
    nj_on = 1;
    for (u32 i = 0; i < 320; i++) p_poke8(0x200000u + 0x10u + i, (u8)(0x80u + i));
    for (u32 i = 0; i < 320; i += 16) p_poke8(0x200000u + 0x10u + i, (u8)(0x30u + i));
    nj_on = 0;
    CHECK(j->n == 40 && j->overflow == 0, "sequential byte table writes use 8-byte journal entries");
    CHECK(uh_replay((volatile nj_hdr *)NJ_AT, NJ_CAP) == 40 && (((const u8 *)target)[0x10] == (u8)(0x40u + 0x10u)) &&
          (((const u8 *)target)[0x10 + 319] == (u8)(0x40u + 0x10u + 319u)), "sequential byte table replay restores all bytes");

    /* clock formatting helper: HH:MM, empty for an invalid RTC value */
    { char cb[8]; fmt_clock(cb, 9, 5); CHECK(same_str(cb, "09:05"), "clock formats 09:05");
      fmt_clock(cb, 23, 59); CHECK(same_str(cb, "23:59"), "clock formats 23:59");
      fmt_clock(cb, 24, 0); CHECK(cb[0] == 0, "clock rejects an invalid hour");
      fmt_clock(cb, 12, 60); CHECK(cb[0] == 0, "clock rejects an invalid minute"); }

    /* key hook site is checked with halfword reads at its 2-aligned address */
    ((volatile u16 *)0x1651dau)[0] = 0xf7ffu; ((volatile u16 *)0x1651dau)[1] = 0xfed2u;
    CHECK(key_hook_site_ok() == 1, "key hook site check accepts the original halfwords");
    ((volatile u16 *)0x1651dau)[1] = 0x1234u;
    CHECK(key_hook_site_ok() == 0, "key hook site check rejects a changed upper halfword");

    /* warm-restart acceptance only keeps the hook when the site holds NOVA's exact bl to key_tramp */
    { u8 ours[4], fake[4] = {0x00, 0xf0, 0x00, 0xf8};      /* any bl: hw1 bits 0xf800 == 0xf000, but not to key_tramp */
      ((volatile u16 *)0x1651dau)[0] = 0xf7ffu; ((volatile u16 *)0x1651dau)[1] = 0xfed2u;
      CHECK(key_hook_start(1) == 1, "cold start installs the key hook");
      key_hook_bl(ours);
      CHECK(same_bytes((const u8 *)0x1651dau, ours, 4), "installed hook holds the bl to key_tramp");
      CHECK(key_hook_start(0) == 1 && same_bytes((const u8 *)0x1651dau, ours, 4), "warm restart keeps our own hook");
      copy_bytes((u8 *)0x1651dau, fake, 4);
      CHECK((p_peek16(KEY_SITE) & 0xf800) == 0xf000 && !same_bytes(fake, ours, 4), "fake hook is a bl other than ours");
      CHECK(key_hook_start(0) == 0, "warm restart rejects another bl at the key site");
      ((volatile u16 *)0x1651dau)[0] = 0x1234u;
      CHECK(key_hook_start(0) == 0, "warm restart rejects a non-bl at the key site");
      CHECK(key_hook_start(1) == 0, "cold start rejects a foreign key site"); }

    /* legacy patch hooks restore only when the site still holds NOVA's generated branch */
    static const u8 IP_ORIG[4] = {0x10, 0xf0, 0xef, 0xfb};
    static const u8 TOUCH_ORIG[4] = {0xed, 0xf1, 0x75, 0xfe};
    u8 *ipsite = (u8 *)0xe6842u, *tsite = (u8 *)0x182408u;
    copy_bytes(ipsite, IP_ORIG, 4); ip_hooked = 0;
    CHECK(p_ip_hook(1) == 1 && !same_bytes(ipsite, IP_ORIG, 4), "p_ip_hook installs its branch");
    CHECK(p_ip_hook(0) == 0 && same_bytes(ipsite, IP_ORIG, 4), "p_ip_hook restores its own branch");
    CHECK(p_ip_hook(1) == 1, "p_ip_hook installs again");
    ipsite[1] = 0x5a;
    CHECK(p_ip_hook(0) == 0 && ipsite[1] == 0x5a, "p_ip_hook leaves a foreign patch untouched");

    copy_bytes(tsite, TOUCH_ORIG, 4); touch_hooked = 0; touch_hold = 0;
    CHECK(p_touch_enable(1) == 1 && !same_bytes(tsite, TOUCH_ORIG, 4), "p_touch_enable installs its branch");
    CHECK(p_touch_enable(0) == 0 && same_bytes(tsite, TOUCH_ORIG, 4), "p_touch_enable restores its own branch");
    CHECK(p_touch_enable(1) == 1, "p_touch_enable installs again");
    tsite[0] = 0x5a;
    CHECK(p_touch_enable(0) == 0 && tsite[0] == 0x5a, "p_touch_enable leaves a foreign patch untouched");

    if (!fails) printf("PASS fw\n");
    return fails ? 1 : 0;
#endif
}
