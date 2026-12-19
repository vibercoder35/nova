/* Host test for g9_folder.c: signature validation, read-only info and next-file name. */
#include <stdio.h>
#include <string.h>
#include "../src/g9_folder.c"

static u8 eep[16]; static u16 dcf_file, dcf_folder, u_folder, u_file, u_per;
u8 p_peek8(u32 a)
{
    if (a >= EEP_PANA && a < EEP_PANA + sizeof eep) return eep[a - EEP_PANA];
    if (a >= FW_NORESET && a < FW_NORESET + 8) return sig_noreset[a - FW_NORESET];
    if (a >= FW_SETFLAG && a < FW_SETFLAG + 8) return sig_setflag[a - FW_SETFLAG];
    return 0;
}
u16 p_peek16(u32 a)
{
    if (a == DCF_STATE) return dcf_file;
    if (a == DCF_STATE + 2) return dcf_folder;
    if (a == U_FOLDER) return u_folder; if (a == U_FILE) return u_file; if (a == U_PERFOLDER) return u_per;
    return 0;
}
int p_recording(void) { return 0; }
int p_ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3) { (void)fn; (void)a0; (void)a1; (void)a2; (void)a3; return 1; }

static int fails;
#define CHECK(c, m) do { if (!(c)) { printf("FAIL %s\n", m); fails++; } } while (0)
int main(void)
{
    g9fo_cfg c = { 1, {0,0,0} }; g9fo_info info; char name[16];
    eep[0] = '_'; eep[1] = 'P'; eep[8] = 'P';
    dcf_file = 490; dcf_folder = 183; u_folder = 183; u_file = 490; u_per = 999;
    CHECK(g9fo_init() == 0, "g9fo_init accepts the stock signatures and prefix");
    CHECK(g9fo_apply(&c) == 0 && g9fo_show_info() == 1, "g9fo_apply stores show_info");
    CHECK(g9fo_get(&info) == 0 && info.valid == 1 && info.folder == 183 && info.next_file == 490 && info.prefix == 'P',
          "g9fo_get returns plausible folder/file info");
    CHECK(g9fo_name(name) == 0 && strcmp(name, "P1830490.JPG") == 0, "g9fo_name builds the next file name");
    dcf_folder = 99;
    CHECK(g9fo_get(&info) == 0 && info.valid == 0 && g9fo_name(name) == G9P_ERR_STATE, "invalid folder is refused");
    eep[8] = 'X';
    CHECK(g9fo_init() != 0, "g9fo_init rejects a foreign EEPROM prefix");
    if (!fails) printf("PASS g9folder\n");
    return fails ? 1 : 0;
}
