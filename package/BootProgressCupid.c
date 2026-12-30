// SPDX-License-Identifier: MIT
// Cupid bring-up page: stage history, console, process count, free pages and
// UFS counters on the firmware's scanout buffer. Uses the sheng core/display
// headers but only the stable kernel/board symbols this port defines.

#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <pexpert/pexpert.h>
#include <kern/thread.h>
#include <kern/clock.h>
#include <kern/sched_prim.h>
#include <kern/processor.h>
#include <kern/misc_protos.h>
#include <kern/boot_progress.h>
#include <IOKit/IOLib.h>

#include "BootProgressCore.h"
#include "BootProgressDisplay.h"
#include "BootProgressPulse.h"

extern int nprocs;
extern unsigned int vm_page_free_count;
extern volatile uint64_t native_ufs_block_reads;
extern volatile uint64_t native_ufs_verified_blocks;
extern volatile uint64_t native_ufs_block_failures;
extern char boot_progress_ext[8][48];
extern volatile int sheng_watchdog_policy_status;
extern volatile int sheng_watchdog_policy_error;
extern const char * volatile sheng_watchdog_policy_stage;
extern volatile uint32_t native_data_persist_state, native_data_persist_header;
extern volatile uint32_t native_data_persist_gpt, native_data_persist_gpt_after, native_data_persist_present;
extern volatile uint32_t native_keyevents_stage;
extern volatile int native_keyevents_status;
extern volatile uint32_t native_keyevents_refused_opens;
/* bsd/dev/cupid_fts.c + cupid_input.c (patches/xnu/cupid-st-fts.patch): touch bring-up diagnostics. */
extern volatile int cupid_touch_opened, cupid_touchd_stage, cupid_touch_fts_state;
extern volatile unsigned cupid_touch_posts, cupid_touch_reads, cupid_touch_drops, cupid_touch_unlock_swipes;
extern volatile uint32_t cupid_fts_reset_diag, cupid_fts_last_event;
extern volatile unsigned cupid_amfi_hits, cupid_dylib_allows;
extern volatile int cupid_touch_inject_matches;
extern volatile int cupid_dylib_aux, cupid_dylib_pid, cupid_inject_pid;
extern volatile int cupid_exit_pid, cupid_exit_status, cupid_exit_count, cupid_exit_name_len;
extern volatile char cupid_exit_name[20];
extern volatile int cupid_wlog_pid, cupid_wlog_count, cupid_wlog_len;
extern volatile char cupid_wlog_text[104];
extern volatile unsigned cupid_sys_count;
extern volatile unsigned short cupid_sys_ring[8];
extern volatile unsigned cupid_touch_open_attempts;
extern volatile int cupid_touch_open_error, cupid_touch_open_pid;
extern volatile int native_gpu_addon4_stage, native_gpu_addon4_status;
extern volatile int native_gpu_addon_files, native_gpu_addon_written, native_gpu_addon_same;
extern volatile int native_gpu_addon_failed, native_gpu_addon_error;
/* Implemented in CupidLegacyDisplayProbe.cpp; weak no-op in generated display stubs. */
extern void native_legacy_status_rows(char *row1, char *row2, unsigned cap);
/* serial_console.c (cupid-early-console.patch): append text to the kernel console
 * ring without drawing it on the panel, so the USB CDC console streams the same
 * touch/exit/dlog/sysc/watch diagnostics without photographs. */
extern void cupid_console_ring_puts(const char *text);
extern int cupid_console_ring_panicked(void);
extern volatile uint32_t cupid_usb_stage, cupid_usb_detail;

/* Adreno 730 bring-up entries, normally compiled into build/adreno740/libAdreno740.a. These weak fallback
 * definitions keep the boot-progress archive linkable when the GPU archive is dropped; the strong probe
 * definitions replace the stubs when the archive is force-loaded (same pattern as SourceStorage's weak
 * boot_progress_poll fallback). On arm64e the address of an unresolved weak import is a hard
 * authenticated-pointer link error, so the optional symbols resolve through these weak definitions instead
 * of a NULL address check: a missing archive leaves the no-op stubs, and the gts8-gpu boot arg alone gates
 * the call. The probe owns its firmware, DCVS, coherent-memory and stop-level boot args (sheng-gpu-addon,
 * gpu-owned-coherent, gts8-gpu-stop, gpu-pin); this hook decides only when to call it, never those
 * arguments' semantics. */
__attribute__((weak)) void gts8_gpu_probe(unsigned mode) { (void)mode; }
__attribute__((weak)) void gts8_gpu_firmware_preload(void) { }

/* Accelerator IOService published by NativeAdrenoPublish once the accelerator registers; weak fallback
 * returns NULL when the GPU archive is absent. Opaque: read only as a present/absent diagnostic on the
 * progress page; non-null here is not a scanout presenter, so it does not by itself yield the CPU page.
 * GOP handoff itself stays on the weak native_gop_handoff_call/memory stubs in CupidGpuStubs.c. */
__attribute__((weak)) void *native_adreno_published_service(void) { return NULL; }

struct bp_panic_info boot_progress_panic_vinfo;
char boot_progress_panic_text[2048];

static struct bp_core state;
static struct bp_display display;
static unsigned enabled, started;
static unsigned bind_count, bind_result;
static uintptr_t bind_base;
static unsigned bind_depth;
static uint64_t frequency, epoch;
static volatile unsigned render_busy;
static volatile unsigned irq_count;
static unsigned gpu_handoff_started, gpu_mode;
/* Firmware Video geometry published by PE_create_console (panic-vinfo.patch). Observation only. */
static volatile unsigned video_seen;
static unsigned video_w, video_h, video_rb, video_depth, video_rawdepth, video_display, video_rotate;
static unsigned long long video_phys;
/* Last exec attempt summary (all processes), updated before the history ring can scroll. */
static unsigned exec_total, exec_failures;
static int exec_last_pid, exec_last_ret;
static char exec_last_name[BP_WATCH_NAME];

static uint64_t
ticks(void)
{
	uint64_t value;
	__asm__ volatile ("mrs %0, cntpct_el0" : "=r" (value));
	return value;
}

static unsigned
seconds(void)
{
	return (unsigned)((ticks() - epoch) / frequency);
}

static int
take(void)
{
	return __atomic_exchange_n(&render_busy, 1, __ATOMIC_ACQUIRE) == 0;
}

static void
release(void)
{
	__atomic_store_n(&render_busy, 0, __ATOMIC_RELEASE);
}

/* Fixed last-watched-event slot: separate from the BP_HISTORY ring so a later
 * milestone cannot evict the launchd/daemon event the bring-up page keeps showing.
 * Called only from the enabled, boot-progress archive entries below. */
static int
watch_prefix(const char *name, const char *prefix)
{
	if (!name) {
		return 0;
	}
	while (*prefix) {
		if (*name++ != *prefix++) {
			return 0;
		}
	}
	return 1;
}

static int
watch_name(const char *name)
{
	return watch_prefix(name, "SpringBoard") || watch_prefix(name, "backboardd") ||
	    watch_prefix(name, "runningboardd") || watch_prefix(name, "launchd") ||
	    watch_prefix(name, "WindowServer") || watch_prefix(name, "loginwindow") ||
	    watch_prefix(name, "FrontBoard") || watch_prefix(name, "BoardServices") ||
	    watch_prefix(name, "assertiond") || watch_prefix(name, "watchdogd") ||
	    watch_prefix(name, "lsd") || watch_prefix(name, "keybagd") ||
	    watch_prefix(name, "cfprefsd") || watch_prefix(name, "containermanagerd") ||
	    watch_prefix(name, "PreBoard") || watch_prefix(name, "preboard");
}

static void
watch_record(int pid, const char *name, const char *text)
{
	state.watch_set = 1;
	state.watch.seconds = seconds();
	state.watch.pid = pid;
	bp_copy_n(state.watch.name, sizeof(state.watch.name), name);
	bp_copy_n(state.watch.text, sizeof(state.watch.text), text);
}

void
boot_progress_exec_note(int pid, const char *name, int ret)
{
	unsigned now;

	if (!enabled || !take()) {
		return;
	}
	now = seconds();
	exec_total++;
	if (ret != 0) {
		exec_failures++;
	}
	exec_last_pid = pid;
	exec_last_ret = ret;
	bp_copy_n(exec_last_name, sizeof(exec_last_name), name ? name : "");
	state.activity_at = now;
	release();
}

static int touch_progress = -1;

static void
draw(unsigned now)
{
	char row[BP_COLS];
	char legacy_row1[96], legacy_row2[96];

	if (!display.bound) {
		return;
	}
	legacy_row1[0] = 0;
	legacy_row2[0] = 0;
	native_legacy_status_rows(legacy_row1, legacy_row2, sizeof(legacy_row1));
	snprintf(row, sizeof(row), "cupid bring-up t=%us idle=%us IRQ=%u procs=%d free=%u",
	    now, now - state.activity_at, irq_count, nprocs, vm_page_free_count);
	bp_line(&display, 0, row, 0xffffffff);
	snprintf(row, sizeof(row), "UFS reads=%llu verified=%llu fail=%llu",
	    (unsigned long long)native_ufs_block_reads,
	    (unsigned long long)native_ufs_verified_blocks,
	    (unsigned long long)native_ufs_block_failures);
	bp_line(&display, 1, row, 0xff00ff00);
	snprintf(row, sizeof(row), "exec n=%u fail=%u last=%d:%.24s ret=%d",
	    exec_total, exec_failures, exec_last_pid, exec_last_name, exec_last_ret);
	bp_line(&display, 2, row, 0xffc0c0c0);
	for (unsigned i = 0; i < BP_HISTORY; i++) {
		unsigned index = (state.history_count + BP_HISTORY - 1 - i) % BP_HISTORY;
		if (!state.history[index].text[0]) {
			continue;
		}
		snprintf(row, sizeof(row), "%3us %s", state.history[index].seconds, state.history[index].text);
		bp_line(&display, 3 + (BP_HISTORY - 1 - i), row, 0xffffff00);
	}
	for (unsigned i = 0; i < BP_LOGS; i++) {
		unsigned index = (state.log_row + 1 + i) % BP_LOGS;
		if (!state.logs[index][0]) {
			continue;
		}
		bp_line(&display, 10 + i, state.logs[index], 0xffc0c0c0);
	}
	bp_line(&display, 9, legacy_row1, 0xff40e0ff);
	bp_line(&display, 25, legacy_row2, 0xff40e0ff);
	snprintf(row, sizeof(row), "watchdog_policy=%d AKS stage=%u status=0x%x refused=%u",
	    sheng_watchdog_policy_status, native_keyevents_stage,
	    (unsigned)native_keyevents_status, native_keyevents_refused_opens);
	bp_line(&display, 26, row, 0xff00ffff);
	bp_line(&display, 27, boot_progress_ext[0], 0xff00ffff);
	/* 0055: show USB log worker milestone/detail on screen, so a panic without
	 * USB enumeration still tells us how far the worker made it. */
	snprintf(row, sizeof(row), "usb st=%u det=0x%08x (ext1 %.32s)",
	    cupid_usb_stage, cupid_usb_detail, boot_progress_ext[1]);
	bp_line(&display, 28, row, 0xff00ffff);
	snprintf(row, sizeof(row), "data st=%u hdr=%u gpt=%u->%u present=%u",
	    native_data_persist_state, native_data_persist_header,
	    native_data_persist_gpt, native_data_persist_gpt_after, native_data_persist_present);
	bp_line(&display, 29, row, 0xff00ffff);
	if (touch_progress < 0) {
		uint32_t touch_value = 0;
		touch_progress = PE_parse_boot_argn("cupid_touch", &touch_value, sizeof(touch_value)) && touch_value != 0;
	}
	if (touch_progress) {
		snprintf(row, sizeof(row), "touch fts=%d open=%d rd=%u post=%u drop=%u sw=%u st=%d inj=%d amfi=%u dyl=%u rst=%u ev=%u",
		    cupid_touch_fts_state, cupid_touch_opened, cupid_touch_reads, cupid_touch_posts,
		    cupid_touch_drops, cupid_touch_unlock_swipes, cupid_touchd_stage, cupid_touch_inject_matches,
		    cupid_amfi_hits, cupid_dylib_allows, cupid_fts_reset_diag, cupid_fts_last_event);
		bp_line(&display, 30, row, 0xff00ff00);
		snprintf(row, sizeof(row), "addon a4=%d/%d f=%d w=%d s=%d fail=%d er=%d",
		    native_gpu_addon4_stage, native_gpu_addon4_status, native_gpu_addon_files,
		    native_gpu_addon_written, native_gpu_addon_same, native_gpu_addon_failed,
		    native_gpu_addon_error);
		bp_line(&display, 27, row, 0xff00ffff);
		snprintf(row, sizeof(row), "touch2 ipid=%d dpid=%d opa=%u oerr=%d opid=%d aux=%d",
		    cupid_inject_pid, cupid_dylib_pid, cupid_touch_open_attempts,
		    cupid_touch_open_error, cupid_touch_open_pid, cupid_dylib_aux);
		bp_line(&display, 32, row, 0xff80ff80);
		{
			char ex_name[21], wlog[96];
			int ci;
			for (ci = 0; ci < 20 && cupid_exit_name[ci]; ci++) ex_name[ci] = cupid_exit_name[ci];
			ex_name[ci] = 0;
			for (ci = 0; ci < 95 && cupid_wlog_text[ci]; ci++) wlog[ci] = cupid_wlog_text[ci];
			wlog[ci] = 0;
			snprintf(row, sizeof(row), "exit pid=%d rv=0x%x n=%d %.16s",
			    cupid_exit_pid, (unsigned)cupid_exit_status, cupid_exit_count, ex_name);
			bp_line(&display, 33, row, 0xff00ffff);
			snprintf(row, sizeof(row), "dlog pid=%d n=%d %.92s",
			    cupid_wlog_pid, cupid_wlog_count, wlog);
			bp_line(&display, 34, row, 0xffff8080);
			{
				unsigned sc = cupid_sys_count;
				unsigned sb = sc > 8 ? sc - 8 : 0;
				snprintf(row, sizeof(row), "sysc n=%u r=%u,%u,%u,%u,%u,%u,%u,%u",
				    sc,
				    cupid_sys_ring[sb & 7], cupid_sys_ring[(sb + 1) & 7],
				    cupid_sys_ring[(sb + 2) & 7], cupid_sys_ring[(sb + 3) & 7],
				    cupid_sys_ring[(sb + 4) & 7], cupid_sys_ring[(sb + 5) & 7],
				    cupid_sys_ring[(sb + 6) & 7], cupid_sys_ring[(sb + 7) & 7]);
				bp_line(&display, 35, row, 0xffffffff);
			}
		}
	} else {
		snprintf(row, sizeof(row), "policy stage=%s err=%d",
		    sheng_watchdog_policy_stage ? sheng_watchdog_policy_stage : "null", sheng_watchdog_policy_error);
		bp_line(&display, 30, row, 0xff00ffff);
	}
	if (video_seen) {
		snprintf(row, sizeof(row), "fb phys=%llx %ux%u rb=%u d=%u raw=%x disp=%u rot=%u",
		    video_phys, video_w, video_h, video_rb, video_depth, video_rawdepth,
		    video_display, video_rotate);
		bp_line(&display, 24, row, 0xff80ff80);
	}
	if (state.watch_set) {
		if (state.watch.name[0]) {
			snprintf(row, sizeof(row), "watch t=%us pid=%d %.24s: %.56s",
			    state.watch.seconds, state.watch.pid, state.watch.name, state.watch.text);
		} else {
			snprintf(row, sizeof(row), "watch t=%us pid=%d %.56s",
			    state.watch.seconds, state.watch.pid, state.watch.text);
		}
		bp_line(&display, 31, row, 0xff00ff00);
	} else {
		bp_line(&display, 31, "watch: (no watched process event yet)", 0xff00ffff);
	}
}

/*
 * Append a compact [cupid-diag] snapshot to the console ring once per monitor
 * tick (1 s).  The USB CDC-ACM worker drains the same ring, so the host sees
 * live touch/exit/dlog/sysc/watch values over the COM port instead of relying
 * on photographs of the progress page.  This never touches the framebuffer.
 */
static void
usb_diag(unsigned now)
{
	char line[512];
	char ex_name[21], wlog[96];
	unsigned sc, sb;
	int ci;

	if (touch_progress < 0) {
		uint32_t touch_value = 0;
		touch_progress = PE_parse_boot_argn("cupid_touch", &touch_value, sizeof(touch_value)) && touch_value != 0;
	}
	snprintf(line, sizeof(line),
	    "[cupid-diag t=%u] touch fts=%d open=%d rd=%u post=%u drop=%u sw=%u st=%d inj=%d amfi=%u dyl=%u rst=%u ev=%u\n",
	    now, cupid_touch_fts_state, cupid_touch_opened, cupid_touch_reads, cupid_touch_posts,
	    cupid_touch_drops, cupid_touch_unlock_swipes, cupid_touchd_stage, cupid_touch_inject_matches,
	    cupid_amfi_hits, cupid_dylib_allows, cupid_fts_reset_diag, cupid_fts_last_event);
	cupid_console_ring_puts(line);
	for (ci = 0; ci < 20 && cupid_exit_name[ci]; ci++) {
		ex_name[ci] = cupid_exit_name[ci];
	}
	ex_name[ci] = 0;
	for (ci = 0; ci < 95 && cupid_wlog_text[ci]; ci++) {
		wlog[ci] = cupid_wlog_text[ci];
	}
	wlog[ci] = 0;
	snprintf(line, sizeof(line),
	    "[cupid-diag] touch2 ipid=%d dpid=%d opa=%u oerr=%d opid=%d aux=%d | exit pid=%d rv=0x%x n=%d %.16s | dlog pid=%d n=%d %.92s\n",
	    cupid_inject_pid, cupid_dylib_pid, cupid_touch_open_attempts,
	    cupid_touch_open_error, cupid_touch_open_pid, cupid_dylib_aux,
	    cupid_exit_pid, (unsigned)cupid_exit_status, cupid_exit_count, ex_name,
	    cupid_wlog_pid, cupid_wlog_count, wlog);
	cupid_console_ring_puts(line);
	sc = cupid_sys_count;
	sb = sc > 8 ? sc - 8 : 0;
	snprintf(line, sizeof(line),
	    "[cupid-diag] sysc n=%u r=%u,%u,%u,%u,%u,%u,%u,%u | watch t=%us pid=%d %.24s: %.56s | panic=%d | usb=%u/%08x\n",
	    sc, cupid_sys_ring[sb & 7], cupid_sys_ring[(sb + 1) & 7],
	    cupid_sys_ring[(sb + 2) & 7], cupid_sys_ring[(sb + 3) & 7],
	    cupid_sys_ring[(sb + 4) & 7], cupid_sys_ring[(sb + 5) & 7],
	    cupid_sys_ring[(sb + 6) & 7], cupid_sys_ring[(sb + 7) & 7],
	    state.watch.seconds, state.watch.pid,
	    state.watch.name[0] ? state.watch.name : "-",
	    state.watch.text[0] ? state.watch.text : "(no watched process event yet)",
	    cupid_console_ring_panicked(),
	    cupid_usb_stage, cupid_usb_detail);
	cupid_console_ring_puts(line);
}

static void
monitor(void *arg, wait_result_t result)
{
	(void)arg;
	(void)result;
	for (;;) {
		IOSleep(1000);
		if (!enabled) {
			continue;
		}
		boot_progress_poll();
		if (!take()) {
			continue;
		}
		draw(seconds());
		release();
		usb_diag(seconds());
	}
}

void
boot_progress_init(void)
{
	unsigned option = 0;

	if (!PE_parse_boot_argn("boot-progress", &option, sizeof(option)) ||
	    (option != 1 && option != 2)) {
		return;
	}
	__asm__ volatile ("mrs %0, cntfrq_el0" : "=r" (frequency));
	if (!frequency) {
		return;
	}
	epoch = ticks();
	state.limit = 120;
	state.stall = 30;
	state.continuous = option == 2;
	enabled = option;
	boot_progress_stage("PE initialized; early native mappings");
}

void
boot_progress_bind(uintptr_t base, unsigned width, unsigned height, unsigned rowbytes, unsigned depth)
{
	if (!enabled || !take()) {
		return;
	}
	bind_count++;
	bind_base = base;
	bind_depth = depth;
	bind_result = 1;
	if (base >= 0xffff000000000000ULL && depth == 32 &&
	    width >= 720 && width <= 4096 && height >= 560 && height <= 4096 &&
	    rowbytes >= width * 4 && rowbytes <= 65536 &&
	    base <= UINTPTR_MAX - (uint64_t)height * rowbytes) {
		display.frame = base;
		display.width = width;
		display.height = height;
		display.stride = rowbytes;
		display.scale = width >= 2160 && height >= 1400 ? 3 : 1;
		memset(display.previous, 0xff, sizeof(display.previous));
		for (unsigned i = 0; i < 48; i++) {
			display.previous[i][BP_COLS - 1] = 0;
		}
		display.bound = 1;
		bind_result = 0;
		bp_panic_bind(&boot_progress_panic_vinfo, base, width, height, rowbytes);
		bp_clear(&display);
		draw(seconds());
	}
	release();
}

void
boot_progress_video_info(unsigned long long phys, unsigned width, unsigned height,
    unsigned rowbytes, unsigned depth, unsigned rawdepth, unsigned display_mode,
    unsigned rotate)
{
	video_phys = phys;
	video_w = width;
	video_h = height;
	video_rb = rowbytes;
	video_depth = depth;
	video_rawdepth = rawdepth;
	video_display = display_mode;
	video_rotate = rotate;
	video_seen = 1;
	if (!enabled || !take()) {
		return;
	}
	if (display.bound) {
		draw(seconds());
	}
	release();
}

int
boot_progress_active(void)
{
	return enabled != 0;
}

void
boot_progress_putc(char c)
{
	unsigned now;

	if (!enabled || !take()) {
		return;
	}
	bp_char(&state, c);
	now = seconds();
	if (!started && c == '\n') {
		draw(now);
	}
	release();
}

void
boot_progress_stage(const char *text)
{
	unsigned now;

	if (!enabled || !take()) {
		return;
	}
	now = seconds();
	if (now >= 120 && text &&
	    ((text[0] == 's' && text[1] == 't' && text[2] == 'k' && text[3] == ':') ||
	     (text[0] == 'k' && text[1] == 't' && text[2] == 'c' && text[3] == ':'))) {
		release();
		return;
	}
	bp_stage(&state, text, now);
	if (!started) {
		draw(now);
	}
	release();
}

void
boot_progress_irq(uint64_t pc, uint64_t psr, uint64_t sp)
{
	(void)pc;
	(void)psr;
	(void)sp;
	__atomic_add_fetch(&irq_count, 1, __ATOMIC_RELAXED);
}

void
boot_progress_poll(void)
{
	unsigned now, reason;

	if (!enabled || !take()) {
		return;
	}
	now = seconds();
	reason = bp_poll(&state, now, native_ufs_block_reads, native_ufs_verified_blocks,
	    native_ufs_block_failures);
	if (reason && !state.continuous) {
		draw(now);
	}
	release();
}

void
boot_progress_start(void)
{
	thread_t thread;

	if (!enabled || started) {
		return;
	}
	started = 1;
	if (kernel_thread_start_priority(monitor, NULL, BASEPRI_KERNEL, &thread) != KERN_SUCCESS) {
		started = 0;
		boot_progress_stage("monitor thread creation FAILED");
		return;
	}
	thread_deallocate(thread);
	boot_progress_stage(state.continuous ?
	    "monitor continuous: deadlines warn only" :
	    "monitor armed: idle 30s / total 120s");
}

/* Display handoff: stop CPU paints once a present display/GPU driver adopts the firmware scanout. The
 * display.yield_requested flag makes bp_clear/bp_line bail out without tearing a half-drawn row. On cupid
 * no GOP/LegacyDisplay presenter exists yet, so nothing calls this at stage 1; the future NativeLegacyDisplay
 * /GopFramebuffer presenter calls it on attach. The probe worker deliberately does not auto-yield: an
 * accelerator IOService publishing is not a scanout presenter, and the CPU progress page must stay visible
 * while native_gop_handoff_call/memory are still weak unsupported stubs. */
void
boot_progress_display_yield(void)
{
	if (!take()) {
		return;
	}
	display.yield_requested = 1;
	release();
}

static void
bp_gpu_handoff_thread(void *arg, wait_result_t result)
{
	unsigned mode = gpu_mode;
	char row[BP_COLS];
	void *service;

	(void)arg;
	(void)result;

	snprintf(row, sizeof(row), "gpu handoff: firmware preload (mode %u)", mode);
	boot_progress_stage(row);
	gts8_gpu_firmware_preload();
	snprintf(row, sizeof(row), "gpu handoff: gts8_gpu_probe(mode %u)", mode);
	boot_progress_stage(row);
	gts8_gpu_probe(mode);
	service = native_adreno_published_service();
	if (service) {
		boot_progress_stage("gpu handoff: accelerator published; CPU page stays until GOP presenter attaches");
	} else {
		boot_progress_stage("gpu handoff: probe returned; CPU page keeps scanout (GOP weak stubs)");
	}
	thread_terminate(current_thread());
}

/* Late-boot display/GPU handoff, called from the 0042 display-handoff xnu patch in bsd_init after the root
 * vnode is published and authenticated. Non-blocking: GPU bring-up runs on its own kernel thread so the
 * progress render and its monitor thread never wait on GPU power sequencing. gts8-gpu=<mode> selects the
 * probe mode; absent/0 leaves the probe unreferenced at runtime. When the GPU archive is dropped the weak
 * stubs above are no-ops, so the call stays harmless. sheng-gpu-addon and the other GPU payload args are
 * left to the probe body; this hook does not override them. */
void
boot_progress_handoff(void)
{
	thread_t thread;
	unsigned mode = 0;

	if (gpu_handoff_started) {
		return;
	}
	PE_parse_boot_argn("gts8-gpu", &mode, sizeof(mode));
	if (!mode) {
		boot_progress_stage("gpu handoff: gts8-gpu=0 (probe off, CPU display only)");
		return;
	}
	gpu_mode = mode;
	gpu_handoff_started = 1;
	if (kernel_thread_start_priority(bp_gpu_handoff_thread, NULL, BASEPRI_KERNEL, &thread) != KERN_SUCCESS) {
		gpu_handoff_started = 0;
		boot_progress_stage("gpu handoff: probe thread start FAILED");
		return;
	}
	thread_deallocate(thread);
	boot_progress_stage("gpu handoff: probe thread armed (non-blocking)");
}

void
boot_progress_user_breakpoint(void *statep, unsigned esr)
{
	(void)statep;
	(void)esr;
}

void
boot_progress_user_abort(void *statep, unsigned esr, uint64_t fault)
{
	(void)statep;
	(void)esr;
	(void)fault;
}

void
boot_progress_critical_exit(int pid, char *name, unsigned long code)
{
	char row[BP_COLS];

	if (!enabled) {
		return;
	}
	watch_record(pid, name, "critical exit");
	snprintf(row, sizeof(row), "critical exit pid=%d %.40s code=%lu", pid, name ? name : "", code);
	boot_progress_stage(row);
}

void
boot_progress_process_stage(int pid, const char *name, const char *text)
{
	char row[BP_COLS];

	if (!enabled) {
		return;
	}
	watch_record(pid, name, text);
	snprintf(row, sizeof(row), "pid=%d %.24s %.60s", pid, name ? name : "", text ? text : "");
	boot_progress_stage(row);
}

void
boot_progress_exit(int pid, const char *name, int status, unsigned ns, uint64_t code)
{
	char row[BP_COLS];
	char watch_text[BP_WATCH_TEXT];

	if (!enabled) {
		return;
	}
	snprintf(watch_text, sizeof(watch_text), "exit st=%d r=%u/%llu",
	    status, ns, (unsigned long long)code);
	if (watch_name(name)) {
		watch_record(pid, name, watch_text);
	}
	snprintf(row, sizeof(row), "exit pid=%d %.24s status=%d %uns code=%llu",
	    pid, name ? name : "", status, ns, (unsigned long long)code);
	boot_progress_stage(row);
}

/*
 * cupid 0044: halt/restart requester recorder.
 *
 * On the cupid bring-up the panic was `Halt/Restart Timed Out @IOPlatformExpert.cpp:884`,
 * the 30s thread_call shutdown-timeout callback; the first halt/restart request was not
 * recorded. The kernel entry points (PEHaltRestartInternal, halt_all_cpus, reboot_kernel)
 * pass a label, the request type/info, their return address (LR) and the approximate
 * caller PC (LR - 4). This sink stamps the uptime and the latest recorded boot stage,
 * mirrors the row into the progress history (visible area) and appends a bounded copy to
 * boot_progress_panic_text so the requester survives into the panic screen after the
 * timeout callback fires. Everything is static and allocation-free; the sink takes the
 * same render lock as the progress page and never blocks on allocations or locks.
 */
static void
halt_panic_append(const char *row)
{
	char extra[BP_COLS + 8];
	size_t cap = sizeof(boot_progress_panic_text);
	size_t at;
	size_t add;
	const char *sep;

	at = strnlen(boot_progress_panic_text, cap - 1);
	if (at >= cap - 2) {
		at = cap - 2;
	}
	sep = (at == 0) ? "" : " | ";
	snprintf(extra, sizeof(extra), "%s%.100s", sep, row);
	add = strnlen(extra, sizeof(extra));
	if (at + add >= cap) {
		add = cap - 1 - at;
	}
	if (add == 0) {
		return;
	}
	memcpy(boot_progress_panic_text + at, extra, add);
	at += add;
	boot_progress_panic_text[at] = '\0';
}

void
boot_progress_halt_diag(const char *where, unsigned int type, unsigned long info,
    unsigned long lr, unsigned long pc)
{
	char row[BP_COLS];
	char stage[BP_COLS];
	const char *st;
	unsigned now = 0;

	if (!enabled) {
		/* Progress page is off: keep only the bounded panic-text record, and do
		 * not touch the timebase state the init path never armed. */
		snprintf(row, sizeof(row),
		    "HALTREQ %-20s type=%u info=%#lx lr=%lx pc=%lx",
		    where ? where : "?", type, info, lr, pc);
		halt_panic_append(row);
		return;
	}
	if (!take()) {
		return;
	}
	now = seconds();
	if (state.history_count != 0) {
		st = state.history[(state.history_count - 1) % BP_HISTORY].text;
	} else {
		st = "";
	}
	snprintf(stage, sizeof(stage), "%.44s", st);
	snprintf(row, sizeof(row),
	    "HALTREQ %-20s type=%u info=%#lx lr=%lx pc=%lx t=%us stage=%s",
	    where ? where : "?", type, info, lr, pc, now, stage[0] ? stage : "-");
	bp_stage(&state, row, now);
	halt_panic_append(row);
	release();
}
