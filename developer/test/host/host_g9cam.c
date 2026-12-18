/* host test: g9_camset.c exports the sed scratch-buffer ownership flag used by feat.c and expo.c. */
#include <stdio.h>
#include "g9ports.h"
#include "gx80.h"
#include "../src/g9_camset.c"
int main(void)
{
    restore_busy = 0; int a = g9cs_scratch_busy();
    restore_busy = 1; int b = g9cs_scratch_busy();
    if (a == 0 && b == 1) { printf("PASS g9cam\n"); return 0; }
    printf("FAIL g9cam %d %d\n", a, b);
    return 1;
}
