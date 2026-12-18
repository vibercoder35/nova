/* host test: bounded NOVA.CFG integer / boolean parsing (src/cfgint.h, used by feat.c and s9menu.c). */
#include <stdio.h>
#include <string.h>
#include "cfgint.h"
static int fails;
static void ival(const char *s, int want_ok, int want_v, const char *want_rest)
{
    const char *p = s; int ok = -1; int v = cfg_int_parse(&p, &ok);
    if (ok != want_ok || (want_ok && v != want_v) || strcmp(p, want_rest) != 0) {
        printf("FAIL int %-16s -> ok=%d v=%d rest='%s' (want ok=%d v=%d rest='%s')\n", s, ok, v, p, want_ok, want_v, want_rest);
        fails++;
    }
}
static void bval(const char *s, int want)
{
    int v = cfg_bool_parse(s);
    if (v != want) { printf("FAIL bool '%s' -> %d (want %d)\n", s, v, want); fails++; }
}
int main(void)
{
    ival("0", 1, 0, "");
    ival("42", 1, 42, "");
    ival("-12", 1, -12, "");
    ival("999999999", 1, 999999999, "");
    ival("-999999999", 1, -999999999, "");
    ival("12abc", 1, 12, "abc");
    ival("12\n", 1, 12, "\n");
    ival("-5x", 1, -5, "x");
    /* 10+ digits: no signed overflow UB, rejected instead of wrapping into an accepted range */
    ival("1000000000", 0, 0, "");
    ival("2147483647", 0, 0, "");
    ival("2147483648", 0, 0, "");
    ival("4294967296", 0, 0, "");
    ival("4294967298", 0, 0, "");
    ival("9999999999", 0, 0, "");
    ival("-2147483648", 0, 0, "");
    ival("0000000001", 0, 0, "");
    ival("", 0, 0, "");
    ival("-", 0, 0, "");
    ival("+5", 0, 0, "+5");
    /* canonical booleans only: "0" or "1" to the end of the line */
    bval("0", 1);
    bval("1", 1);
    bval("0\n", 1);
    bval("1\r\n", 1);
    bval("2", 0);
    bval("-5", 0);
    bval("10\n", 0);
    bval("1x", 0);
    bval("", 0);
    if (!fails) printf("PASS cfgint\n");
    return fails ? 1 : 0;
}
