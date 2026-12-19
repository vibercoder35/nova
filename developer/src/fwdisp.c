/* fwdisp.c -- card dispatcher (port13): one SD card layout for v1.2 and v1.3 bodies.
 *
 * Card:  a:\GX80LDR.BIN  this dispatcher (< 2 KiB, GXLD header, linked at 0x800000 like every payload)
 *        a:\NOVA12.BIN   NOVA payload built for v1.2   (= out/GX80LDR_nova.BIN)
 *        a:\NOVA13.BIN   NOVA payload built for v1.3   (= out/v13/GX80LDR_nova.BIN)
 * The SD loader copies GX80LDR.BIN to 0x800000 and calls 0x800009 at every card mount (media task). The dispatcher:
 *   1. identifies the firmware (fwid.h: four program words); unknown firmware -> returns, nothing happens;
 *   2. copies a small position-independent stub + parameters to 0x90ff00 (free RAM above every NOVA image, below the PC
 *      tools' area at 0x910000), makes it executable (D-cache clean to PoU, I-cache + branch predictor invalidate);
 *   3. the stub reads NOVA12.BIN or NOVA13.BIN with that firmware's own file API (fs_open/fs_read/fs_close, fwid.h) to
 *      0x800000 (max 1 MiB, as the loader), checks the GXLD magic, cleans/invalidates the caches over the image and calls
 *      the payload's entry 0x800009 with the loader's argument; its return value is returned to the loader.
 * Card re-inserted while NOVA runs: the loader first copies this dispatcher over the first bytes of the running payload.
 * nova_payload.ld reserves the payload's first 2 KiB for the header and nova_entry (never executed by NOVA's task), and
 * the dispatcher is asserted to fit in it; the stub then re-reads the same payload (identical bytes, as the loader itself
 * does without a dispatcher) and nova_entry sees its task alive and returns.
 * b18: before step 2, uh_run() (unhook.h) restores every hook site of the previous NOVA instance (power-switch restart:
 * RAM and therefore every patch survive, NOVA's task does not).
 * If the matching NOVA file is missing, the stub returns before anything was overwritten except 0x800000.. by a failed
 * read (nothing is called then).  Version-independent file: port13 never rewrites it. */
#include "fwid.h"
#include "unhook.h"                                /* b18: warm restart (power switch keeps RAM) */
typedef unsigned int u32;
typedef struct { u32 fs_open, fs_read, fs_close, dst, max, entry, arg, magic; char path[16]; } disp_par;
#define STUB_AT 0x0090ff00u                 /* b25: stub (<= 0xc0) + parameters at +0xc0, up to 0x90fff0 (b18-b24: 0x90f800 / +0x400;
                                               the warm-restart journal now runs up to 0x90ff00, unhook.h) */
#define PAR_OFF 0xc0u
extern const char fwdisp_stub_start[], fwdisp_stub_end[];
/* the stub: r0 = disp_par *.  Position independent (no literal pool, no absolute address). */
__attribute__((naked, section(".text.stub"))) void fwdisp_stub(void)
{
    __asm__ volatile(
        ".global fwdisp_stub_start\n.global fwdisp_stub_end\n"
        "fwdisp_stub_start:\n"
        "  push {r4-r8, lr}\n"
        "  sub sp, sp, #0x40\n"                 /* fs_file (0x20 bytes) at sp */
        "  mov r4, r0\n"                        /* r4 = par */
        "  mov r0, sp\n  add r1, r4, #32\n  movs r2, #2\n  movs r3, #0\n"
        "  ldr r12, [r4, #0]\n  blx r12\n"      /* fs_open(f, path, 2, 0): 0 = ok */
        "  cmp r0, #0\n  bne 9f\n"
        "  movs r5, #0\n"                       /* r5 = total */
        "1: ldr r2, [r4, #16]\n  subs r2, r2, r5\n  beq 5f\n"   /* room left; at the limit probe for EOF */
        "  mov r6, #0x40000\n  cmp r2, r6\n  it hi\n  movhi r2, r6\n  mov r7, r2\n"   /* want = min(room, 256 KiB) */
        "  mov r0, sp\n  ldr r1, [r4, #12]\n  add r1, r1, r5\n"
        "  ldr r12, [r4, #4]\n  blx r12\n"      /* fs_read(f, dst + total, want) */
        "  cmp r0, #0\n  blt 8f\n"              /* 0x8000xxxx = error */
        "  add r5, r5, r0\n  cmp r0, r7\n  beq 1b\n"   /* short read = end of file, falls through to close */
        "2: mov r0, sp\n  ldr r12, [r4, #8]\n  blx r12\n"   /* fs_close */
        "  ldr r0, [r4, #12]\n  ldr r1, [r0]\n  ldr r2, [r4, #28]\n  cmp r1, r2\n  bne 7f\n"   /* 'GXLD' */
        "  lsrs r2, r5, #11\n  beq 7f\n"       /* < 2 KiB: truncated / not a payload */
        "  ldr r0, [r4, #12]\n  bic r0, r0, #63\n  ldr r1, [r4, #12]\n  add r1, r1, r5\n"
        "3: mcr p15, 0, r0, c7, c11, 1\n  add r0, r0, #64\n  cmp r0, r1\n  blo 3b\n"   /* DCCMVAU: image to PoU */
        "  dsb\n  movs r0, #0\n  mcr p15, 0, r0, c7, c1, 0\n  mcr p15, 0, r0, c7, c1, 6\n  dsb\n  isb\n"   /* ICIALLUIS, BPIALLIS */
        "  ldr r0, [r4, #24]\n  ldr r12, [r4, #20]\n  blx r12\n"   /* entry(arg) */
        "  b 6f\n"
        "7: mvn r0, #202\n  b 6f\n"             /* file too short / not a payload: nothing called */
        /* Probe before label 8 and fall through: clang 22.1.8 emits an undefined .Ltmp8 for a second 8f reference. */
        "5: movs r2, #4\n  mov r0, sp\n  add r1, sp, #0x20\n  ldr r12, [r4, #4]\n  blx r12\n"
        "  cmp r0, #0\n  beq 2b\n"                /* limit reached: EOF -> close; extra byte / read error falls through to 8 */
        "8: mov r0, sp\n  ldr r12, [r4, #8]\n  blx r12\n  mvn r0, #203\n  b 6f\n"   /* read error / payload larger than max */
        "9: mvn r0, #200\n"                     /* no such file */
        "6: add sp, sp, #0x40\n  pop {r4-r8, pc}\n"
        "fwdisp_stub_end:\n");
}
static void cache_sync(u32 a, u32 n)
{
    for (u32 p = a & ~63u; p < a + n; p += 64) __asm__ volatile("mcr p15, 0, %0, c7, c11, 1" :: "r"(p) : "memory");
    __asm__ volatile("dsb\n movs r0, #0\n mcr p15, 0, r0, c7, c1, 0\n mcr p15, 0, r0, c7, c1, 6\n dsb\n isb" ::: "r0", "memory");
}
__attribute__((section(".text.entry"))) int fwdisp_entry(void *arg)
{
    int fw = fwid_detect();
    if (fw != 12 && fw != 13) return -199;                             /* unknown firmware: stay out */
    if (uh_run(fw) < 0) return 1;                  /* b20: a journalled NOVA task is alive (card re-inserted / swapped while NOVA
                                                      runs): load NOTHING (b18 re-read the payload over the running image;
                                                      a different build on a swapped card would have crashed the camera) */
    /* b18: undo every hook of the previous NOVA while its code is still intact
                                                      (the loader only overwrote 0x800000.. with this file); no-op while a
                                                      journalled NOVA task is alive (card re-inserted), see unhook.h */
    const u32 *fs = fw == 12 ? FWID_FS_V12 : FWID_FS_V13;
    u32 n = (u32)(fwdisp_stub_end - fwdisp_stub_start);
    volatile char *d = (volatile char *)STUB_AT; const char *s = fwdisp_stub_start;
    for (u32 i = 0; i < n; i++) d[i] = s[i];
    disp_par *p = (disp_par *)(STUB_AT + PAR_OFF);
    p->fs_open = fs[0] | 1; p->fs_read = fs[1] | 1; p->fs_close = fs[2] | 1;
    p->dst = 0x800000u; p->max = 0x100000u; p->entry = 0x800009u; p->arg = (u32)arg; p->magic = 0x444c5847u;
    const char *name = fw == 12 ? "a:\\NOVA12.BIN" : "a:\\NOVA13.BIN";
    for (int i = 0; i < 16; i++) { p->path[i] = name[i]; if (!name[i]) break; }
    cache_sync(STUB_AT, PAR_OFF + sizeof *p);
    return ((int (*)(disp_par *))(STUB_AT | 1))(p);
}
