/* cfgint.h -- bounded decimal parsing for NOVA.CFG lines (feat.c cfg_parse and s9menu.c s9_cfg_line).
 * At most 9 digits are accepted, so the value fits a signed 32-bit int without signed overflow (the old loop had no
 * limit: a long number wrapped and the wrapped value could land inside an accepted range). *ok = 0 when there was no
 * digit or the number was too long; *pp is advanced past the digits either way (the caller checks the delimiter). */
#pragma once
static inline int cfg_int_parse(const char **pp, int *ok)
{
    const char *q = *pp; int v = 0, neg = 0, n = 0;
    if (*q == '-') { neg = 1; q++; }
    for (; *q >= '0' && *q <= '9'; q++, n++) if (n < 9) v = v * 10 + (*q - '0');
    *pp = q;
    *ok = n > 0 && n <= 9;
    return *ok ? (neg ? -v : v) : 0;
}
/* a canonical boolean in NOVA.CFG: exactly "0" or "1" up to the line end (one shared copy: the image is tight) */
static __attribute__((noinline)) int cfg_bool_parse(const char *v)
{
    return (v[0] == '0' || v[0] == '1') && (!v[1] || v[1] == '\n' || v[1] == '\r');
}
