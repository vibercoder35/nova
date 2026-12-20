/* NOVA <-> native camera UI integration (GX80 firmware v1.2 ONLY; every patch checks the original bytes first).
 * Pass night2MENU, 19 Nov 2026.  Analysis and addresses: map/native-integration.md.
 *
 * All functions return >= 0 on success, < 0 on failure (nothing changed on failure).  Every *_enable() saves what it
 * changes and the matching *_disable() puts back exactly those bytes (only if they still hold our values).
 * RAM only: nothing here writes the settings area except fn_assign() (Fn slot byte, see below) and the style value
 * that the user selects himself through the native menu.
 *
 * Context rules (map/native-integration.md §C):
 *   - ui_hook_enable/disable, cinelike_enable, fn_hook_enable/disable, setup_hook_enable/disable: any task (word or
 *     4-byte code patches done with the platform's IRQ-locked p_code_patch); NOT from an interrupt.
 *   - ui_call(): any task (short IRQ-locked enqueue).  The work runs later in the UI task (210).
 *   - ui_wait(): only from a task that is NOT the UI task (NOVA's own task); never from a handler or a queued job.
 *   - fn / setup handlers run IN the UI task: they must not block (no dly_tsk, no file I/O, no ui_wait).
 */
#pragma once
#include "plat.h"

/* ---------------- C. run code in the UI task ---------------- */
#define UI_QLEN      16          /* jobs in flight (power of two) */
#define UI_POLL_MS   20          /* receive slice while the hook is installed: max. latency of a queued job ~30 ms */
int  ui_hook_enable(void);       /* patch 0xa355c: bl 0x2b903e -> bl nv_ui_recv */
void ui_hook_disable(void);
int  ui_hook_active(void);
/* queue fn(a0..a3) for the UI task (fn: Thumb address with bit 0 set, e.g. 0x392078|1, or a C function).
 * returns a ticket (> 0) or -1 (hook not installed) / -2 (queue full) */
int  ui_call(u32 fn, u32 a0, u32 a1, u32 a2, u32 a3);
/* wait (polling with the given sleep function, e.g. dly_tsk) until the job has run; 0 = done (*ret = return value),
 * -1 = timeout, -2 = called from the UI task (would deadlock), -3 = ticket unknown/overwritten */
int  ui_wait(int ticket, u32 timeout_ms, u32 *ret, void (*sleep_ms)(u32));
void ui_wake(void);              /* optional: post the firmware's own idle-tick message 0xd2003 to mailbox 0x9e */
u32  ui_jobs_done(void);

/* ---------------- A. Cinelike D / Cinelike V in the native Photo Style menu ---------------- */
int  cinelike_enable(void);      /* allowed lists (40 descriptor words + live copy) + menu value list (13 refs) */
/* fallback: style to select if the current style is 8 or 9 (0 = Standard); needs ui_hook (setter runs in the UI task).
 * returns 0, or -1 if the style could not be switched (patches are still removed). */
int  cinelike_disable(int fallback);
int  cinelike_active(void);
int  cinelike_current_style(void);           /* mirror 0x1f600c8+0x161 */

/* ---------------- B1. Fn button function for NOVA ---------------- */
#define NV_FN_CODE 0x62          /* "no action" code in the firmware's executor (tbb 0x217ef0 -> 0x217f86, same as Off) */
int  fn_hook_enable(void (*handler)(int code));  /* patch 0x217e3a entry -> nv_fn_tramp */
void fn_hook_disable(void);
/* store NV_FN_CODE in the REC Fn slot's RAM working copy only (mirror 0x1f6028f+slot; the saved area U 0x400df+slot is
 * not touched, so nothing persists at power-off). Slots 0..12 (physical Fn1..Fn4 and touch tabs Fn5..Fn9 = 0..8). */
int  fn_assign(int slot);
int  fn_extra_set(int (*h)(int code));   /* G9P: NOVA Fn A / B (codes 0x63 / 0x64), g9menu.c */
void fn_unassign(void);          /* puts the saved function code back (if the slot still holds NV_FN_CODE) */

/* ---------------- B2. optional: Setup menu row "Online Manual" (id 0xcf) opens NOVA ---------------- */
int  setup_hook_enable(void (*handler)(void));  /* patch 0x232082: bl 0x3b81aa -> bl nv_setup_entry */
void setup_hook_disable(void);
