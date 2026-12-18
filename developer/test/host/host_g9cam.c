/* host test: g9_camset.c restore ownership token state machine and delete guards. */
#include <stdio.h>
#include <string.h>
#include "g9ports.h"
#include "gx80.h"
#include "../src/g9_camset.c"

static int writes, fails, rec;
u8 p_peek8(u32 a) { (void)a; return 0; }
u16 p_peek16(u32 a) { (void)a; return 0; }
u32 p_peek32(u32 a) { (void)a; return 0; }
void p_poke8(u32 a, u8 v) { (void)a; (void)v; }
int p_recording(void) { return rec; }
u32 p_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 0; }
int p_file_read(const char *p, void *d, u32 m) { (void)p; (void)d; (void)m; return 0; }
int p_file_write(const char *p, const void *s, u32 n) { (void)p; (void)s; writes++; return (int)n; }
int p_ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 1; }
int ui_wait(int t, u32 ms, u32 *ret, void (*s)(u32)) { (void)t; (void)ms; (void)ret; (void)s; return -1; }

#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    static u8 dummy[64];
    restore_busy = 0;
    CHECK(g9cs_scratch_busy() == 0, "g9cs scratch starts free");
    u32 t1 = restore_next_tag();
    CHECK((t1 & 1u) && t1 != 0, "fresh restore token is odd and nonzero");
    restore_busy = (int)t1;
    CHECK(g9cs_scratch_busy() == (int)t1, "queued restore reports scratch busy");
    /* timeout cancels a queued job; a later job with the old token must not touch filebuf */
    CHECK(restore_cancel_queued(t1) == 1 && restore_busy == 0, "timeout cancels a queued restore");
    CHECK(g9cs_commit_job((u32)dummy, 64, 0, t1) == G9P_ERR_STATE && restore_busy == 0,
          "cancelled restore job refuses to read filebuf");
    /* a new restore with a fresh token must not be stolen by the old cancelled job */
    u32 t2 = restore_next_tag();
    restore_busy = (int)t2;
    CHECK(restore_take(t1) == 0 && restore_busy == (int)t2, "old cancelled job cannot take a newer restore");
    CHECK(g9cs_commit_job((u32)dummy, 64, 0, t1) == G9P_ERR_STATE && restore_busy == (int)t2,
          "old queued job rejects before reading newer filebuf");
    CHECK(restore_take(t2) == 1 && restore_busy == (int)(t2 + 1u), "current job takes queued restore into running state");
    CHECK(restore_take(t2) == 0 && restore_busy == (int)(t2 + 1u), "running restore cannot be taken twice");
    CHECK(restore_cancel_queued(t2) == 0 && restore_busy == (int)(t2 + 1u), "timeout cannot cancel a running restore");
    restore_busy = 0;
    /* delete guards */
    inited = 0; restore_busy = 1; writes = 0; rec = 0;
    CHECK(g9cs_delete(1) == G9P_ERR_STATE && writes == 0, "delete refuses while restore owns scratch");
    restore_busy = 0; rec = 1;
    CHECK(g9cs_delete(1) == G9P_ERR_STATE && writes == 0, "delete refuses while recording");
    rec = 0; inited = G9P_ERR_VERSION;
    CHECK(g9cs_delete(1) == G9P_ERR_VERSION && writes == 0, "delete refuses on unsupported firmware");
    inited = 0;
    CHECK(g9cs_delete(1) == 0 && writes == 1, "delete writes invalid header in safe state");
    if (!fails) printf("PASS g9cam\n");
    return fails ? 1 : 0;
}
