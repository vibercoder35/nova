/* usbcam.h — "USB webcam" streaming service for NOVA (GX80 firmware v1.2). Pass eveCAM, 19 Nov 2026.
 * NOTHING HERE HAS RUN ON HARDWARE. Evidence for every address: map/webcam.md.
 *
 * Architecture ("pull" over the existing vendor interface, no new USB code in the camera):
 *   camera  : a frame source fills a small ring of frame slots in group-A DRAM and publishes a 512-byte header
 *             (ucam_hdr) next to it.
 *   host    : reads the header and then the newest slot with the firmware's own CBW "E2" bulk memory read
 *             (postboot5 0x139558a: one 31-byte CBW, then ONE DMA bulk-IN transfer of N*512 bytes straight from RAM,
 *             then a 13-byte CSW). That command is already in the firmware, ungated, and shares endpoints 0x01/0x82
 *             with the simple service protocol used by mon.py; the two never run at the same time because the host
 *             issues them one after another from one process.
 *   torn-read protection: a slot's seq is set to 0 *before* the producer starts writing it and to a fresh non-zero
 *             value after; the host re-reads the header after reading the slot (that read is also the next frame's
 *             header read) and keeps the frame only if the slot's seq is unchanged.
 *
 * Sources (one at a time; both use the display object's MONW capture service, so they also exclude NOVA's own
 * live-view analysis p_lv_start() and the camera's Wi-Fi remote live view):
 *   UCAM_FMT_MJPEG : the firmware's Wi-Fi live-view JPEG pipeline (display capture -> hardware resize -> hardware
 *                    JPEG encoder), started WITHOUT Wi-Fi through app_net_if_start_rec_liveview (0x2df304); the
 *                    per-frame callback pointer at RAM 0x0200d140 (normally 0x2defe5 = hand the frame to netmw) is
 *                    replaced by ucam_jpeg_cb, which copies the JPEG into the ring. 640x480 (or 320x240), ~30 KB.
 *                    v2 (pass ucamHD, 21 Nov 2026): also 1280x720 and 1920x1080. The pipeline's capture source is
 *                    the TV display object (0x0206af6c, index 1) run as a VIRTUAL monitor (set_mode 1: output type 4,
 *                    size = the encoder size, set_size) whenever HDMI is not in use; its layout code has native
 *                    720/1080/2160-line cases (the HDMI modes, 0x104304). So an HD encoder size makes the firmware
 *                    lay out and capture an HD TV picture, not upscale the 640x480 one (map/webcam.md section 9;
 *                    emulated, unproven on hardware). For HD the virtual monitor's aspect is set to 16:9 (square
 *                    pixels) with the firmware's own set_size (vtable +0x58), which re-runs the layout.
 *   UCAM_FMT_NV16  : raw 4:2:2 semi-planar 640x480 (stride 896) captured by MONW directly into ring slots in the R1
 *                    work area (only in plain recording-mode live view, p_arena_free()). 860160 bytes per frame.
 * Constraints: freestanding C, plat.h only, no float, no 64-bit division, no unaligned access. */
#pragma once
#include "plat.h"

#define UCAM_MAGIC      0x4d435847u      /* "GXCM" little-endian, at hdr+0                                       */
#define UCAM_VERSION    1u
#define UCAM_HDR_SIZE   512u
#define UCAM_NSLOT_MAX  4u

enum { UCAM_FMT_NONE = 0, UCAM_FMT_MJPEG = 1, UCAM_FMT_NV16 = 2 };
enum { UCAM_ST_OFF = 0, UCAM_ST_RUN = 1, UCAM_ST_STOPPING = 2, UCAM_ST_ERR = 3 };
enum { UCAM_CMD_NONE = 0, UCAM_CMD_START_MJPEG = 1, UCAM_CMD_START_RAW = 2, UCAM_CMD_STOP = 3,
       UCAM_CMD_CAPWIN = 4  /* v5 (diagnostic): MJPEG running -> capture window of the next dumps. arg = x/8 | (y/8) << 8 |
                               (w/8) << 16 | (h/8) << 24 with clip off (cfg +0x14/+0x18/+0x1c at obj+0x138/+0x13c/+0x140);
                               arg 0 = back to clip on (the firmware's layer rectangle). Restored on stop. */ };
/* MJPEG size codes (cmd_arg bits 0..3, ucam_start_mjpeg size bits 0..3) and flags (bits 4..7) */
enum { UCAM_SZ_640 = 0, UCAM_SZ_320 = 1, UCAM_SZ_1280 = 2, UCAM_SZ_1920 = 3, UCAM_SZ_960 = 4,
       UCAM_SZ_3840 = 5 /* experiment: 3840x2160; JPEG capped by the allocator-11 budget (map/webcam.md 9.2) */, UCAM_NSZ = 6 };
#define UCAM_F_FW_ASPECT 0x10u   /* HD: keep the firmware's 4:3 virtual-monitor aspect (experiment; default 16:9)  */
#define UCAM_F_KEEP_MON  0x20u   /* v3: start the firmware exactly as for 640x480 (virtual monitor 640x480, the mode
                                    verified on hardware) and only then set the encoder to the requested size. The
                                    capture (clip 1) is the TV picture layer rectangle, 960x720 on the camera (b22),
                                    so 960x720 is encoded without scaling. Bigger sizes in this mode are upscaled.   */
#define UCAM_F_NO_LWRAP  0x40u   /* v3: do not count capture completions (no listener wrapper)                      */
#define UCAM_F2_VFMT     0x100u  /* v4 (size word bit 8 = cmd_arg bit 25): make the TV output a real HD output first,
                                    exactly as an HDMI hot-plug does: AVIO_ChangeVFmt_by_AVJ(cfg {size 2/4/5 = 720p/1080p/
                                    2160p, ext 3, rate 2}, 1) (0x2b6bee; caller in the HDMI manager 0x328948). The TV
                                    display object then refreshes its spec (0x30e728 -> 0x30dc10: 1280x720 / 1920x1080 /
                                    3840x2160, type 3) and the firmware lays out and composes the genuine HD layer (same
                                    words as with a monitor: dumps/hdmi). ucam_poll waits for that layer, then starts the
                                    capture with UCAM_F_FORCE_TV. Stop restores the saved configuration (0 = no TV).    */
#define UCAM_F2_LAYERJPEG 0x200u /* v6 (cmd_arg bit 26, implies UCAM_F2_VFMT): no MONW capture at all. Once the HD TV layer
                                    exists, the encoder is switched on (0x2fb81c(1)) and NOVA itself submits encoder jobs
                                    whose source descriptor is the TV layer descriptor (obj+0x20, same layout as the
                                    capture info: fmt, type, Y, type, C, strides, w|h) through the firmware's own job
                                    entry 0x2fb77e (bufobj NULL, flag 1 = encode as is). Self-clocked from the frame
                                    callback, at most one job outstanding, paced to UCAM_LAY_MIN_MS.                    */
#define UCAM_F2_TVCOND   0x1000u /* (cmd_arg bit 29, with UCAM_F2_LAYERJPEG) experiment b24: a real HDMI attach also raises
                                    camera-mode condition 2 ([0x01d7ca24+8] = 1) and the mode arbiter switches to mode 2
                                    (object 0x01d7caac), whose live view runs the 3840x2160 readout (0x01d78010/14 1530x516
                                    -> 3840x2160 in the owner's snapshots) that the HDMI layer is scaled from. NOVA raises
                                    that condition itself (0x25fb6e(2,1), then the arbiter's own re-evaluation 0x25fb18 ->
                                    0x25fa9a -> 0x25f8fa, as 0x25fcc8 does), re-asserts it if a later recompute drops it,
                                    and clears it again on stop.                                                        */
#define UCAM_F2_ATTACH   0x4000u /* (cmd_arg bit 31, with UCAM_F2_VFMT) the HDMI manager's own output request instead of a
                                    bare ChangeVFmt: 0x36b1a6(cfg[12], 0) with the configuration a real 1080p monitor
                                    leaves at 0x01f52298 ({1, 4, fmt, 0, 0, 0, 0, 2, 1, 0, 0, 0}, fmt 3/4/5 = 720p/1080p/
                                    2160p, 0x36ab24 table). The manager then runs its attach transition itself (connected
                                    flag 0x01d784e4+0x14, HDMI audio path, ChangeVFmt through 0x2b6c3a). Detach on stop =
                                    the same call with the configuration saved before (disconnected: {1, 5, 0, ..., 1}). */
#define UCAM_F_FORCE_TV  0x80u   /* v4 (HDMI probe): with a real HDMI output active (TV obj +0x153 set, output type
                                    +0x18 == 3) the firmware captures the LCD (0x30e95e). This flag makes it pick the
                                    TV object anyway (type word 3 -> 2 only for the duration of the 0x2df304 call, then
                                    restored) and afterwards puts the TV back into real-output mode (set_mode 0), so
                                    the capture (clip 1) follows the genuine HDMI picture layer. Reversible on stop.  */
/* hdr.caps bits (0 in builds before v2: the host must not ask those for HD sizes) */
#define UCAM_CAP_HD      1u      /* HD size path (b25: size code 3, 1920x1080, with UCAM_F2_VFMT | UCAM_F2_LAYERJPEG)     */
#define UCAM_CAP_DIAG    2u      /* hdr 0x60..0x7b carry the source diagnostics below                              */
#define UCAM_CAP_V6      16u     /* v6: UCAM_F2_LAYERJPEG                                                           */
#define UCAM_CAP_SLOT0   32u     /* b38: hdr 0x160 = the TV OSD's +0x10 buffer (the only one the PC may read)       */
#define UCAM_CAP_V4      8u      /* v4: UCAM_F2_VFMT, UCAM_F_FORCE_TV, 3840x2160 code                              */
#define UCAM_CAP_V3      4u      /* v3: size code 4 (960x720), UCAM_F_KEEP_MON, extended diagnostics at 0xc0        */

/* error codes (negative returns and hdr.last_err) */
enum { UCAM_E_STATE = -1, UCAM_E_BUSY = -2, UCAM_E_ORIG = -3, UCAM_E_NOOBJ = -4, UCAM_E_MEM = -5, UCAM_E_CFG = -6,
       UCAM_E_SLOW = -12 /* 4K layer mode: 3 encodes in a row slower than 45 ms: posting stopped before the engine hangs */,
       UCAM_E_HOSTGONE = -11 /* layer mode: the PC stopped its keep-alive for UCAM_HOST_MS (crashed / unplugged) */,
       UCAM_E_MODECHG = -10 /* layer mode: the camera left the HD TV mode repeatedly (menu / playback / mode dial) */,
       UCAM_E_TVGONE = -9 /* layer mode: the TV output is no longer the HD output it was started on (no more frames) */,
       UCAM_E_VFMT = -8 /* v4: the TV output did not become the requested HD output within 6 s (reverted) */,
       UCAM_E_STALL = -7 /* running, but the firmware produced no frame for UCAM_STALL_MS (sticky until next start) */ };

typedef struct {            /* 16 bytes */
    u32 seq;                /* 0 = being written / invalid, else frame sequence number (never 0 when valid)      */
    u32 len;                /* payload bytes (JPEG length, or stride*h*2 for NV16)                                */
    u32 addr;               /* CPU address of the payload (group A, < 0x10000000, 512-aligned) - host reads here  */
    u32 tick;               /* p_ticks() when published                                                           */
} ucam_slot;

/* The header (512 bytes). Offsets are part of the host protocol (gx80cam.py, class Ring):
 * 0x00 magic UCAM_MAGIC | 0x04 version | 0x08 hdr_size 512 | 0x0c state UCAM_ST_*
 * 0x10 format UCAM_FMT_* | 0x14 u16 width, u16 height | 0x18 stride (NV16 luma line bytes, 0 for MJPEG) | 0x1c nslots
 * 0x20 latest (newest complete slot, 0xffffffff = none) | 0x24 seq of that frame | 0x28 produced | 0x2c dropped
 * 0x30 too_big (JPEG > slot_size) | 0x34 last_err | 0x38 tick of last publish | 0x3c fw_frames (encoder counter
 *      [0x01d7c910+0x44] for MJPEG, captures for NV16) | 0x40 heartbeat (++ per ucam_poll) | 0x44 slot_size
 * 0x48 cmd (UCAM_CMD_*, host-written with pokes) | 0x4c cmd_arg (MJPEG: bits 0..3 size 0=640x480 1=320x240,
 *      bits 8..31 JPEG budget, 0 = default) | 0x50 cmd_seq (host ++ after writing cmd/arg) | 0x54 cmd_ack (camera
 *      copies cmd_seq when done) | 0x58 cmd_ret | 0x5c budget in use | 0x80 slot[4] (16 B each)
 * v2 (version stays 1, old hosts keep working; zero in older builds):
 *      cmd_arg bits 0..3 = UCAM_SZ_* (2 = 1280x720, 3 = 1920x1080), bits 4..7 = UCAM_F_*
 * 0x60 src_obj   display object the firmware captures from (MJPEG; refreshed by ucam_poll)
 * 0x64 src_info  bits 0..7 its index (0 LCD, 1 TV), 8..15 its mode +0x118 (1 = virtual monitor), bit 16 = 16:9 applied,
 *                bit 17 = UCAM_F_FORCE_TV took effect
 * 0x68 layer_wh  its picture layer 0 source size (w | h << 16)      0x6c layer_handle  layer 0 Y buffer handle
 * 0x70 layer_rect layer 0 display size (w | h << 16)                 0x74 out_wh  virtual monitor size (obj+0x120)
 * 0x78 jpeg_wh   size of the picture the encoder last scaled to ([0x01d7c910+0x38], = JPEG size)
 * 0x7c caps      UCAM_CAP_*
 * v3 extended diagnostics (ucam_poll, while running), in the header's tail:
 * 0xc0 cap_xy/0xc4 cap_wh   rectangle of the last capture issued (display obj+0x144, s16 x,y / u16 w,h)
 * 0xc8 l0_xy  layer 0 position (obj+0x40)    0xcc l_en  layer 0 enable bytes obj+0x54/55 | layer 1 obj+0x94/95 << 16
 * 0xd0 monw_state [0x01d761a4+8]   0xd4 monw_trans [+0x10] ("skip for monw in trans")   0xd8 monw_prohib [+0x18]
 * 0xdc capflags [0x01d7d2c4] (4 bytes)   0xe0 obj+0x150..0x153 (+0x151 configured, +0x152 capturing, +0x153 active)
 * 0xe4 lst_ok / 0xe8 lst_fail  capture completions passed to the firmware listener with status 0 / 1 (wrapper)
 * 0xec lst_wh  size of the last completed capture (cap_info +0x1c)   0xf0 enc_wh encoder w | h << 16 now
 * 0xf4 mode   size code | flags used by the last start */
typedef struct {
    u32 magic, version, hdr_size, state;              /* 0x00 */
    u32 format; u16 width, height; u32 stride, nslots;/* 0x10 */
    u32 latest, seq, produced, dropped;               /* 0x20 */
    u32 too_big, last_err, tick, fw_frames;           /* 0x30 */
    u32 heartbeat, slot_size, cmd, cmd_arg;           /* 0x40 */
    u32 cmd_seq, cmd_ack, cmd_ret, budget;            /* 0x50 cmd_ret = result of the last command, budget = JPEG budget in use */
    u32 src_obj, src_info, layer_wh, layer_handle;    /* 0x60 diagnostics (v2)                                       */
    u32 layer_rect, out_wh, jpeg_wh, caps;            /* 0x70                                                         */
    ucam_slot slot[UCAM_NSLOT_MAX];                   /* 0x80 */
    u32 pad0[(0xc0 - 0x80 - UCAM_NSLOT_MAX * 16) / 4];
    u32 cap_xy, cap_wh, l0_xy, l_en;                  /* 0xc0 v3 extended diagnostics                                  */
    u32 monw_state, monw_trans, monw_prohib, capflags;/* 0xd0                                                           */
    u32 obj150, lst_ok, lst_fail, lst_wh;             /* 0xe0                                                           */
    u32 enc_wh, mode, host_alive;                     /* 0xf0; 0xf8 host keep-alive counter (written by the PC, v8)    */
    u32 osd_addr, osd_pic_xy, osd_pic_wh, osd_flags;  /* 0xfc v9 HUD: front OSD buffer (CPU, ARGB 1280x720, stride 5120;
                                                         the LCD shows its top-left 720x480), LCD picture rectangle,
                                                         flags bit 0 = NOVA option "Webcam: camera HUD (experimental)", bit 1 = LCD valid,
                                                         bit 2 = TV valid (osd_diag, written by NOVA's task) */
    u32 exp;                                          /* 0x10c recording experiments (written by the PC before a start):
                                                         bit 0 encode during recording, bit 1 small buffers (no R1 use:
                                                         firmware JPEG buffer 0x15144500, budget 0xb000, 2-slot ring in it),
                                                         bits 16..31 minimum ms between jobs while recording */
    u32 tvosd_addr;                                   /* 0x110 front OSD buffer the TV output scans (surface record
                                                         [0x03dc3090+0x2c]; ARGB 1280x720, stride 5120): the HDMI HUD */
    u32 now;                                          /* 0x114 p_ticks() at the last ucam_poll (PC latency estimate) */
    u32 st_desc[8];                                   /* 0x118 stall diagnostics: TV layer descriptor of the last job  */
    u32 st_enc[4];                                    /* 0x138 encoder [+0], [+4], [+0x24], [+0x44] when the stall began */
    u32 st_tick, st_posted, st_count, lay_changes;    /* 0x148 tick, jobs posted, stalls seen, TV layer changes seen    */
    u32 tvosd_wh, tvosd_stride;                       /* 0x158 b24 final: TV OSD surface w | h << 16 and stride (bytes):
                                                         1920x1080 / 7680 with an HDMI sink (own surface record 0x03dc2fc0,
                                                         buffers 0x16xxxxxx); 1280x720 / 5120 when the TV mirrors the LCD */
    u32 tvosd_slot0;                                  /* 0x160 b38: the TV OSD record's +0x10 buffer (CPU address), the only
                                                         one the PC may read: E2 reads of the +0x14 buffer stalled the
                                                         encoder feed after ~20 s (exp. 2: +0x10 3 min clean); 0 = none */
    u32 pad[(UCAM_HDR_SIZE - 0x164) / 4];
} ucam_hdr;

/* ---- API (NOVA task context unless stated) ---- */
int  ucam_init(void);                         /* once; builds the header (state OFF). 0 = ok                       */
u32  ucam_hdr_addr(void);                     /* CPU address of the header (what the host reads)                   */
int  ucam_start_mjpeg(int size, u32 budget);  /* size: UCAM_SZ_* | UCAM_F_*; budget 0 = default for the size          */
int  ucam_start_raw(void);                    /* NV16 640x480 into the R1 arena (plain live view only)              */
int  ucam_stop(void);                         /* asynchronous; finished by ucam_poll() >= UCAM_STOP_MS later       */
void ucam_poll(void);                         /* call every ~10..100 ms from NOVA's task: host commands, stop, heartbeat */
int  ucam_state(void);
extern int ucam_hud_on;                       /* NOVA menu "Webcam: camera HUD (experimental)" (NOVA.CFG webcam_hud), default 0 */
u32  ucam_frames(void);                       /* frames published since start (menu status line) */
int  ucam_last_err(void);

/* exported for the emulation test / hooks */
void ucam_jpeg_cb(u32 ctx, u32 frame_no, u32 buf, u32 len);   /* encoder output task context (0x2fb3fa)       */

/* ---- firmware v1.2 addresses used (see map/webcam.md) ---- */
#define UCAM_FW_CBTAB          0x0200d134u   /* WLV encoder callback block {ctx, start, stop, frame, frame2}     CERTAIN */
#define UCAM_FW_CB_FRAME_OFF   0x0cu         /* frame callback slot (called by 0x2fb3fa)                          CERTAIN */
#define UCAM_FW_CB_START_ORIG  0x002def05u   /* bx lr                                                             CERTAIN */
#define UCAM_FW_CB_STOP_ORIG   0x002def07u   /* bx lr                                                             CERTAIN */
#define UCAM_FW_CB_FRAME_ORIG  0x002defe5u   /* frame -> netmw (Wi-Fi)                                            CERTAIN */
#define UCAM_FW_ENC            0x01d7c910u   /* encoder state: +0 on, +4 running, +0xc/+0x10 w/h, +0x18 budget, +0x44 frames CERTAIN */
#define UCAM_FW_LVC            0x01d7c960u   /* LV client state: +4 inited, +0xc capture enable (rec mode), +0x10 running,
                                                +0x14 display wrapper in use (wrapper+8 = display object)        CERTAIN */
#define UCAM_FW_ENC_LASTWH_OFF 0x38u         /* [enc+0x38] u16 w, [enc+0x3a] u16 h of the last scaled picture (0x2fb5b0) CERTAIN */
#define UCAM_DISP_IDX_OFF      0x08u         /* display object: index 0 = LCD, 1 = TV (DYC writer 0x30d116)       CERTAIN */
#define UCAM_DISP_MODE_OFF     0x118u        /* display object: mode, 1 = virtual monitor (set_mode, vt +0x54)    CERTAIN */
#define UCAM_DISP_OUTWH_OFF    0x120u        /* display object: virtual monitor size (set_size, vt +0x58)         CERTAIN */
#define UCAM_FW_MONW_ST        0x01d761a4u   /* AVIO MONW driver state: +8 state, +0x10 in transition, +0x18 prohibited CERTAIN */
#define UCAM_FW_CAPFLAGS       0x01d7d2c4u   /* capture service flags {active, layer-clip ok, pending, ...}       CERTAIN */
#define UCAM_FW_WLV_LISTENER   0x002df13bu   /* firmware capture listener of the WLV client (cfg +8)              CERTAIN */
#define UCAM_DISP_CFGFN_OFF    0x12cu        /* display object: capture cfg copy at +0x124, listener fn at +0x12c CERTAIN */
#define UCAM_FW_ENC_ONOFF      0x002fb81cu   /* encoder on/off (posts start/stop jobs 0x2fb3d4/0x2fb3ec)          CERTAIN */
#define UCAM_FW_ENC_JOB        0x002fb77eu   /* job(word0, const desc[8], bufobj, flag): queue a frame for 0x2fb480  CERTAIN */
#define UCAM_LAY_MIN_MS        30u
#define UCAM_HOST_MS           10000u
#define UCAM_TVC_MAX           3u            /* re-raises of condition 2 before the stream gives up (UCAM_E_MODECHG) */
#define UCAM_FW_ALLOC11        0x02012ff4u   /* JPEG output allocator {vt 0x6b73fc, .., +0xc base handle 0x15144500, +0x10
                                                size 0x80000, +0x14 block list (empty = points to itself), +0x30/+0x34
                                                ring pointers}; class methods 0x30a458 (first fit over [base, base+size)) CERTAIN */
#define UCAM_ALLOC11_VT        0x006b73fcu
#define UCAM_ALLOC11_BASE      0x15144500u
#define UCAM_ALLOC11_SIZE      0x00080000u
#define UCAM_BIGOUT_CPU        (UCAM_ARENA + 0x00800000u)   /* v6: JPEG output buffer while streaming (R1 arena) */
#define UCAM_BIGOUT_SIZE       0x00400000u   /* 4 MiB (att8: 8 MiB made the 4K stall come earlier: back to the proven range) */
#define UCAM_SMALL_A11         0x00058800u   /* small experiment: allocator 11 limited to two 0x2c400 buffers     */
#define UCAM_SMALL_BUDGET      0x0000b000u
#define UCAM_SMALL_RING        0x0519ce00u   /* CPU, inside the firmware's own JPEG buffer region (0x05144500+0x80000) */
#define UCAM_SMALL_SLOT        0x00010000u
#define UCAM_BUDGET_BIG        0x0007f000u   /* att8: two 4K output buffers (0x400 + 4 x budget) must fit the 4 MiB */   /* v6 layer mode: budget cap with the big output buffer (768 KiB)     */
#define UCAM_JPEG_SLOT_BIG     0x00100000u   /* v6 layer mode ring slots (1 MiB; a frame is accepted up to 1.3 x budget) */
#define UCAM_FW_COND_SET       0x0025fb6eu   /* (cond, on): [0x01d7ca24 + 4*cond] = on (1/2)                     CERTAIN */
#define UCAM_FW_COND_SELECT    0x0025fb18u   /* () -> highest-priority active camera-mode condition (table 0x6b5454) CERTAIN */
#define UCAM_FW_COND_APPLY     0x0025fa9au   /* (mode) -> switch to that camera mode                             LIKELY */
#define UCAM_FW_COND_POST      0x0025f8fau   /* () follow-up of the mode switch (0x25fcfe tail call)              LIKELY */
#define UCAM_FW_CONDFLAGS      0x01d7ca24u
#define UCAM_FW_OSD_SCREEN     0x03dc3058u   /* LCD screen entry: surface = [+0x2c]; front = [surf+0xe]==1 ? [surf+0x10] : [surf+0x14]
                                                (handles 0x1xxxxxxx = group A; map/ui-osd-drawing.md 0)            CERTAIN */
#define UCAM_FW_HDMI_REQUEST   0x0036b1a6u   /* HDMI manager: output request (cfg*, flag) -> transition 0x36b04a   CERTAIN code */
#define UCAM_FW_HDMI_CFG       0x01f52298u   /* manager's requested output configuration, 12 words                    CERTAIN */
#define UCAM_FW_HDMI_HPD       0x01f5631du   /* u8 1 = HDMI sink connected (HPD predicate 0x2895ea via 0x21a090; 0 -> 1 with a
                                                monitor in the owner's snapshots). The main state machine 0x288182 builds
                                                the manager's request from it: 0 -> "disconnected" -> detach.     CERTAIN code */
#define UCAM_HPD_SITE          0x0021a090u   /* "HDMI sink connected?" (ldr r0,=0x01f5631c; ldrb r0,[r0,#1]; cmp; ...; 14 callers
                                                incl. the HPD predicate 0x2895ea). b24 att3: the byte is rewritten to 0 from
                                                the real (low) hot-plug line after the attach -> detach. While the virtual
                                                cable is on, the first 4 bytes become movs r0,#1; bx lr.      CERTAIN code */
#define UCAM_FMT_SITE          0x0028d418u   /* HDMI output-format selector (one caller, 0x2882c6, in the main state machine's
                                                HDMI decision): returns the table index (8 = 1080p -> request format 4);
                                                patched to return 8 while the virtual cable is on.          CERTAIN code */
#define UCAM_FW_TV_SCREEN      0x03dc3090u   /* TV screen entry (as the LCD entry 0x03dc3058): surface record at +0x2c   CERTAIN */
#define UCAM_FW_HDMI_MGR       0x01d784e4u   /* manager state: +8 state (0/1 idle), +0x14 connected                 CERTAIN */
#define UCAM_FW_VFMT_CHANGE    0x002b6beeu   /* AVIO_ChangeVFmt_by_AVJ(const u32 cfg[12], 1): queued to the VFmt task  CERTAIN */
#define UCAM_FW_VFMT_CFG       0x01d766c4u   /* current cfg {lcdevf, size, npal, ext, aspect, rate, dimension, ..}; no TV:
                                                all 0; 1080p monitor: size 4, ext 3, rate 2 (owner's snapshots)   CERTAIN */
#define UCAM_FW_VFMT_MERGE     0x01d76674u   /* != 0: ChangeVFmt keeps ext etc. from the current cfg (0x2b6aa4)   CERTAIN */
#define UCAM_VFMT_WORDS        12u
#define UCAM_VFMT_SETTLE_MS    500u
#define UCAM_VFMT_TIMEOUT_MS   6000u
#define UCAM_DISP_SETMODE_VT   0x54u         /* set_mode(obj, v); notifies a re-layout when the mode changes   CERTAIN */
#define UCAM_DISP_ACTIVE_OFF   0x153u        /* display object: u8, real output active (TV: HDMI)               CERTAIN */
#define UCAM_DISP_OTYPE_OFF    0x18u         /* display object: output spec type (spec +0xc); 3 -> WLV uses the LCD CERTAIN */
#define UCAM_DISP_SETSIZE_VT   0x58u         /* set_size(obj, const u16 {aspect w, aspect h, w, h}); notifies a re-layout
                                                (event 3, 0x30e9b0) when mode == 1                                 CERTAIN */
#define UCAM_FW_LV_INIT        0x002df15eu   /* one-time init: reserve 0x400, 640x480, budget, register cb table  CERTAIN */
#define UCAM_FW_LV_START       0x002df304u   /* app_net_if_start_rec_liveview                                     CERTAIN */
#define UCAM_FW_LV_STOP        0x002df332u   /* its stop counterpart (0x314cc8)                                   CERTAIN */
#define UCAM_FW_ENC_SIZE       0x002fb850u   /* (w, h)                                                            CERTAIN */
#define UCAM_FW_ENC_BUDGET     0x002fb866u   /* (bytes) target JPEG size; firmware: 0x7333 @640, 0x3999 @320      CERTAIN code, unit LIKELY */
#define UCAM_FW_DISPOBJ_PTR    0x01d766acu   /* LCD display object                                                CERTAIN */
#define UCAM_FW_MEMMODE        0x03c5b1f4u   /* memory mode, 0x18 = recording-mode live view                     LIKELY */
#define UCAM_FW_DCACHE_CLEAN_INV 0x00434028u /* ARM (no Thumb bit)                                                CERTAIN (lv_access.h) */
#define UCAM_JPEG_RESERVE      0x400u        /* JPEG starts at buf + [0x01d7c910+0x14] = 0x400                    LIKELY */

#define UCAM_STOP_MS     150u
#define UCAM_ARENA       0x0c000000u          /* R1 work area, free in memory mode 0x18 only (system-api §2.4)     LIKELY */
#define UCAM_RAW_W       640u
#define UCAM_RAW_H       480u
#define UCAM_RAW_STRIDE  896u
#define UCAM_RAW_BYTES   (UCAM_RAW_STRIDE * UCAM_RAW_H * 2u)   /* 0xd2000 */
#ifndef UCAM_JPEG_SLOT
#define UCAM_JPEG_SLOT   0xC000u              /* 48 KiB per JPEG slot (firmware budget at 640x480 is 0x7333)      */
#endif
#ifndef UCAM_JPEG_NSLOT
#define UCAM_JPEG_NSLOT  3u
#endif
#define UCAM_JPEG_SLOT_HD 0x40000u            /* 256 KiB per slot for 1280x720 / 1920x1080 (budget <= 0x1f000)    */
#define UCAM_BUDGET_MAX   0x1f000u            /* output buffer 0x400 + 4*budget must fit allocator 11 (0x80000)   */
#define UCAM_STALL_MS     3000u
