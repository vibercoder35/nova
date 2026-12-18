/* host test for s9menu.c nova_ref(): side-less subpage items resolve through nv[] and are added on demand. */
#include <stdio.h>
#include <string.h>
#include "../src/s9menu.c"

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    static item a, b, c, sub_items[2];
    static page sub, sub2;
    memset(&a, 0, sizeof a); memset(&b, 0, sizeof b); memset(&c, 0, sizeof c);
    a.label = "Night mode"; a.type = IT_TOGGLE; b.label = "AF scope"; b.type = IT_CHOICE; c.label = "Other toggle"; c.type = IT_TOGGLE;
    sub_items[0] = a; sub_items[1] = b;
    memset(&sub, 0, sizeof sub); memset(&sub2, 0, sizeof sub2);
    sub.title = "Night mode"; sub.items = sub_items; sub.n = 2;
    sub2.title = "AF scope"; sub2.items = &c; sub2.n = 1;
    memset(nv, 0, sizeof nv); memset(nvpg, 0, sizeof nvpg); nnv = 0;
    CHECK(nova_ref(&b, &sub) == 0 && nnv == 1 && nv[0] == &b && nvpg[0] == &sub, "side-less subpage item added to nv[]");
    CHECK(nova_ref(&b, &sub) == 0 && nnv == 1, "second lookup returns the same entry without a duplicate");
    CHECK(nova_ref(&c, &sub2) == 1 && nnv == 2 && nv[1] == &c, "another subpage item gets its own entry");
    CHECK(nova_ref(&a, 0) == -1, "missing page for an unknown item is refused safely");
    nnv = NV_MAX;
    CHECK(nova_ref(&a, &sub) == -1 && nnv == NV_MAX, "full nv[] refuses new items without overflow");
    /* truncated UTF-8 at the end of a string must not make next_cp read past NUL */
    const char *u = "\xe2"; unsigned cp = next_cp(&u);
    CHECK(cp == 0xfffdu && *u == 0, "s9 next_cp handles a truncated 3-byte lead at NUL");
    u = "\xf0\x9f"; cp = next_cp(&u);
    CHECK(cp == 0xfffdu && *u == 0, "s9 next_cp handles a truncated 4-byte sequence");
    u = "\xc3\xa9"; cp = next_cp(&u);
    CHECK(cp == 0xe9 && *u == 0, "s9 next_cp still decodes valid UTF-8");
    if (!fails) printf("PASS s9ref\n");
    return fails ? 1 : 0;
}
