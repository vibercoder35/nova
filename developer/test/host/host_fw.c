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
    void *touchpage = mmap((void *)0x182000u, 0x2000u, PROT_READ | PROT_WRITE,
                           MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    void *dcache_page = mmap((void *)0x434000u, 0x1000u, PROT_READ | PROT_WRITE | PROT_EXEC,
                             MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    CHECK(irq_page != MAP_FAILED && jpage != MAP_FAILED && target != MAP_FAILED &&
          ippage != MAP_FAILED && touchpage != MAP_FAILED && dcache_page != MAP_FAILED, "fw host mappings");
    if (irq_page == MAP_FAILED || jpage == MAP_FAILED || target == MAP_FAILED ||
        ippage == MAP_FAILED || touchpage == MAP_FAILED || dcache_page == MAP_FAILED) return 1;
    put_i386_inc((void *)0x31cccu, &irq_locks, 1);
    put_i386_inc((void *)0x31d60u, &irq_restores, 1);
    { unsigned char *dc = (unsigned char *)dcache_page + 0x13c;   /* dcache_clean() at 0x43413c */
      dc[0] = 0xf3; dc[1] = 0x0f; dc[2] = 0x1e; dc[3] = 0xfa;    /* endbr64 */
      dc[4] = 0xc3; }                                            /* ret */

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
    nj_note(0x200100u, b, 4, 1);
    CHECK(j->n == NJ_CAP && j->overflow == 1, "journal rejects a code patch when completely full");
    nj_on = 0;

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
