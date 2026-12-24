// SPDX-License-Identifier: BSD-2-Clause-Patent
// Cupid (Xiaomi 12, SM8450) offline Legacy display probe: instantiate the owned IOMobileFramebufferLegacy
// subclass against the firmware GOP console and wire the gop framebuffer nub. Trimmed from
// UniXNU-sheng package/LegacyDisplayProbe.cpp: no HID/touch/keyboard, keystore, ext display, Audio,
// Wifi/Bluetooth or SM8550 DPU path; this revision is CPU copy scanout only (fb-gpu=0, dpu-scanout=0).
//
// Progress-page handoff: the first prepare-scanout call yields the CPU boot-progress page through
// boot_progress_display_yield(). boot_progress_handoff() is NOT called: that hook arms the A730 GPU
// probe on its own thread and belongs to the GPU line, not this display bring-up.
#include <IOKit/IOPlatformExpert.h>
#include <IOKit/IODeviceMemory.h>
#include <IOKit/IODeviceTreeSupport.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOUserClient.h>
#include <libkern/c++/OSMetaClass.h>
#include <libkern/c++/OSSerialize.h>
#include <libkern/c++/OSData.h>
#include <kern/task.h>
#include <kern/thread.h>
#include <sys/proc.h>
#include <pexpert/pexpert.h>
#include <mach/kmod.h>

extern "C" kmod_info_t g_kernel_kmod_info;
extern "C" void native_legacy_display_static_init(void) __asm__("__GLOBAL__sub_I_NativeLegacyDisplay.cpp");
extern "C" IOService *native_legacy_display_allocate(void);
extern "C" void native_gop_presenter_static_init(void) __asm__("__GLOBAL__sub_I_NativeGOPPresenter.cpp");
extern "C" IOService *native_gop_presenter_create(void);

// Boot progress: yield only. boot_progress_handoff() (GPU probe launcher) is intentionally not referenced.
extern "C" void boot_progress_display_yield(void);

extern "C" {
volatile uint32_t native_legacy_stage;
volatile int native_legacy_meta_status = -1;
volatile uint32_t native_legacy_init_result, native_legacy_start_result, native_legacy_probe_match;
volatile uint32_t native_legacy_parent_match, native_legacy_object_size, native_legacy_released;
volatile uint64_t native_legacy_object;
volatile int native_legacy_surface_status = -1;
volatile uint32_t native_legacy_surface_found;
volatile uint64_t native_legacy_video_base, native_legacy_video_bytes;
volatile uint64_t native_legacy_gop_map, native_legacy_gop_virtual, native_legacy_gop_physical, native_legacy_gop_bytes;
volatile uint32_t native_legacy_gop_width, native_legacy_gop_height;
volatile uint32_t native_legacy_registration_calls, native_legacy_properties_length;
char native_legacy_properties[4096];
volatile uint32_t native_legacy_dt_attached;
volatile uint32_t native_legacy_swap_validation_calls, native_legacy_swap_validation_result, native_legacy_swap_validation_reason;
volatile uint64_t native_legacy_swap_request, native_legacy_swap_surface;
volatile uint32_t native_legacy_transfer_calls;
volatile int native_legacy_transfer_status = -1;
volatile uint64_t native_legacy_transfer_bytes, native_legacy_transfer_request;
volatile uint32_t native_legacy_retirement_calls, native_legacy_retired_generation, native_legacy_presented_generation, native_legacy_retired_frames;
volatile uint32_t native_legacy_prepare_calls, native_legacy_prepare_reason, native_legacy_prepare_attempts;
volatile uint32_t native_legacy_client_calls, native_legacy_client_type;
volatile int native_legacy_client_pid = -1;
volatile uint64_t native_legacy_client_task, native_legacy_client_object;
volatile uint32_t native_legacy_pm_stage, native_legacy_pm_calls, native_legacy_pm_callbacks, native_legacy_pm_ordinal;
volatile int native_legacy_pm_status = -1;
volatile uint32_t native_legacy_swap_stage_arg;
volatile int native_legacy_client_status = -1;
volatile uint32_t native_legacy_guard_slot;
volatile uint64_t native_legacy_guard_object, native_legacy_guard_caller;

// native_legacy_formats / native_legacy_swapstat / native_legacy_swap_timeouts / native_legacy_c2_stats are
// defined by NativeLegacyDisplay.cpp; the Adreno archive keeps only weak fallbacks for when this archive is
// absent. Do not redefine them here.

extern kern_return_t OSKextLoadKextWithIdentifier(const char *);
}

static IOService *pendingLegacyDisplay;
static IOService *activeLegacyDisplay;
static bool progress_yielded;

extern "C" void
native_legacy_status_rows(char *row1, char *row2, unsigned cap)
{
    if (!row1 || !row2 || cap == 0) {
        return;
    }
    snprintf(row1, cap, "lg st=%u md=%d in=%u sf=%d/%u pr=%u st=%u dt=%u y=%u",
             native_legacy_stage, native_legacy_meta_status, native_legacy_init_result,
             native_legacy_surface_status, native_legacy_surface_found,
             native_legacy_probe_match, native_legacy_start_result,
             native_legacy_dt_attached, progress_yielded ? 1u : 0u);
    snprintf(row2, cap, "lg cli=%u pid=%d pre=%u sw=%u/%u xf=%u/%d pm=%u/%d",
             native_legacy_client_calls, native_legacy_client_pid,
             native_legacy_prepare_calls, native_legacy_swap_validation_calls,
             native_legacy_swap_validation_result, native_legacy_transfer_calls,
             (int)native_legacy_transfer_status,
             native_legacy_pm_stage, native_legacy_pm_status);
}

__attribute__((noinline)) static void
native_legacy_display_checkpoint(void)
{
    __asm__ volatile("" ::: "memory");
    if (native_legacy_stage == 10) {
        return;
    }
    IOLog("NativeLegacyDisplay: not published: stage %u meta %d init %u surface %d/%u probe %u start %u dt %u\n",
          native_legacy_stage, native_legacy_meta_status, native_legacy_init_result, native_legacy_surface_status,
          native_legacy_surface_found, native_legacy_probe_match, native_legacy_start_result, native_legacy_dt_attached);
}

// ---------------------------------------------------------------------------------------------------------------------
// Observation hooks called by NativeLegacyDisplay / NativeGOPPresenter. Counters only on this revision.
// ---------------------------------------------------------------------------------------------------------------------
extern "C" {

bool
native_legacy_prepare_scanout(void)
{
    native_legacy_prepare_calls = native_legacy_prepare_calls + 1;
    native_legacy_prepare_reason = 0;
    native_legacy_prepare_attempts = 1;
    // First prepare, before the first accepted swap: hand the firmware scanout over to the display and
    // stop the CPU progress page from painting over it. Does not arm any GPU probe.
    if (!progress_yielded) {
        boot_progress_display_yield();
        progress_yielded = true;
    }
    return true;
}

void
native_legacy_registration_observed(IOService *display)
{
    native_legacy_registration_calls = native_legacy_registration_calls + 1;
    OSSerialize *xml = OSSerialize::withCapacity(2048);
    if (xml && display->serializeProperties(xml)) {
        unsigned size = xml->getLength();
        if (size >= sizeof(native_legacy_properties)) {
            size = sizeof(native_legacy_properties) - 1;
        }
        memcpy(native_legacy_properties, xml->text(), size);
        native_legacy_properties[size] = 0;
        native_legacy_properties_length = size;
    }
    OSSafeReleaseNULL(xml);
}

void
native_legacy_frame_observed(unsigned kind, uint64_t count, uint64_t minx, uint64_t miny, uint64_t maxx, uint64_t maxy)
{
    (void)kind; (void)count; (void)minx; (void)miny; (void)maxx; (void)maxy;
}

void
native_legacy_frame_colors_observed(const uint32_t *colors, const uint64_t *counts, uint64_t other)
{
    (void)colors; (void)counts; (void)other;
}

void
native_legacy_swap_validation_observed(bool accepted, unsigned reason, const void *request, const void *surface)
{
    native_legacy_swap_validation_calls = native_legacy_swap_validation_calls + 1;
    native_legacy_swap_validation_result = accepted ? 1 : 0;
    native_legacy_swap_validation_reason = reason;
    native_legacy_swap_request = (uintptr_t)request;
    native_legacy_swap_surface = (uintptr_t)surface;
}

void
native_legacy_surface_rejected(uint64_t a, uint64_t b, uint32_t c, uint32_t d, uint64_t e, uint64_t f, uint64_t g)
{
    (void)a; (void)b; (void)c; (void)d; (void)e; (void)f; (void)g;
}

void
native_legacy_swap_stage(unsigned stage)
{
    native_legacy_swap_stage_arg = stage;
}

void
native_legacy_client_enter(task_t task, uint32_t type)
{
    native_legacy_client_calls = native_legacy_client_calls + 1;
    native_legacy_client_task = (uintptr_t)task;
    native_legacy_client_type = type;
    native_legacy_client_pid = task ? proc_pid((proc_t)get_bsdtask_info(task)) : 0;
}

void
native_legacy_client_observed(IOReturn status, IOUserClient *client)
{
    native_legacy_client_object = (uintptr_t)client;
    native_legacy_client_status = status;
}

void
native_legacy_pm_observed(unsigned stage, IOReturn status, unsigned long ordinal)
{
    native_legacy_pm_stage = stage;
    native_legacy_pm_status = status;
    native_legacy_pm_ordinal = (uint32_t)ordinal;
    native_legacy_pm_calls = native_legacy_pm_calls + 1;
    if (stage == 3) {
        native_legacy_pm_callbacks = native_legacy_pm_callbacks + 1;
    }
}

void
native_legacy_retirement_observed(IOService *display)
{
    (void)display;
    native_legacy_retirement_calls = native_legacy_retirement_calls + 1;
}

bool
native_legacy_gop_mapping_observed(IOService *object, IOMemoryMap *mapping, uint32_t width, uint32_t height)
{
    native_legacy_gop_map = (uintptr_t)mapping;
    native_legacy_gop_width = width;
    native_legacy_gop_height = height;
    if (mapping) {
        native_legacy_gop_virtual = mapping->getVirtualAddress();
        native_legacy_gop_physical = mapping->getPhysicalAddress();
        native_legacy_gop_bytes = mapping->getLength();
    }
    (void)object;
    return true;
}

void
native_legacy_transfer_observed(IOReturn status, const void *request, uint64_t bytes)
{
    native_legacy_transfer_calls = native_legacy_transfer_calls + 1;
    native_legacy_transfer_status = status;
    native_legacy_transfer_request = (uintptr_t)request;
    native_legacy_transfer_bytes = bytes;
}

void
native_legacy_copy_timing_observed(uint64_t ticks, uint64_t bytes)
{
    (void)ticks; (void)bytes;
}

// CPU copy scanout: no GPU client takes the surface, so the GPU offer never wins.
bool
native_legacy_gpu_offer(void *display, IOMemoryDescriptor *memory, uint64_t stride,
                        uint32_t width, uint32_t height, uint32_t format)
{
    (void)display; (void)memory; (void)stride; (void)width; (void)height; (void)format;
    return false;
}

// GPU fallback on the CPU-only revision: record the refusal/failure reason, keep the CPU copy path.
void
native_legacy_gpu_fallback_observed(int status)
{
    (void)status;
}

// Refresh tick counters only; the platform vblank subscription belongs to the GPU/DPU line, not this
// CPU scanout archive.
static volatile uint64_t legacy_vsync_events[6];
static volatile unsigned legacy_vsync_hz;
void
native_legacy_vsync_observed(unsigned event, unsigned hz)
{
    if (event < 6) {
        legacy_vsync_events[event] = legacy_vsync_events[event] + 1;
    }
    legacy_vsync_hz = hz;
}

// One of the unclassified backend leaves was reached. Name it and stop, with the lifecycle state the
// panic screen reads. Mirrors the psyche probe guard; this archive owns the owned subclass leaves.
__attribute__((noreturn, noinline)) void
native_legacy_backend_guard(unsigned slot, void *object, void *caller)
{
    native_legacy_guard_slot = slot;
    native_legacy_guard_object = (uintptr_t)object;
    native_legacy_guard_caller = (uintptr_t)caller;
    panic("NativeLegacyDisplay: leaf=%u caller=%llx stage=%u PM=%u swap=%u/%u copy=%08x bytes=%llu retire=%u prepare=%u/%u",
          slot, (uint64_t)(uintptr_t)caller, native_legacy_stage, native_legacy_pm_stage,
          native_legacy_swap_validation_result, native_legacy_swap_validation_reason,
          (unsigned)native_legacy_transfer_status, native_legacy_transfer_bytes, native_legacy_retirement_calls,
          native_legacy_prepare_reason, native_legacy_prepare_attempts);
}

// ---------------------------------------------------------------------------------------------------------------------
// Probe entry: run class constructors once, allocate the owned subclass, check the console geometry.
// ---------------------------------------------------------------------------------------------------------------------
void
native_legacy_display_probe(void)
{
    if (native_legacy_stage) {
        return;
    }
    native_legacy_stage = 1;
    void *handle = OSMetaClass::preModLoad(g_kernel_kmod_info.name);
    if (!handle) {
        native_legacy_display_checkpoint();
        return;
    }
    native_legacy_display_static_init();
    native_gop_presenter_static_init();
    native_legacy_meta_status = OSMetaClass::postModLoad(handle);
    if (native_legacy_meta_status) {
        native_legacy_display_checkpoint();
        return;
    }

    PE_Video video = {};
    native_legacy_stage = 2;
    if (PE_current_console(&video) || !video.v_baseAddr || !video.v_width || !video.v_height || video.v_depth != 32 ||
        video.v_rotate || video.v_width > 16384 || video.v_height > 16384 || video.v_rowBytes < video.v_width * 4 ||
        video.v_rowBytes > UINT64_MAX / video.v_height) {
        native_legacy_display_checkpoint();
        return;
    }

    IOService *display = native_legacy_display_allocate();
    native_legacy_object = (uintptr_t)display;
    if (!display) {
        native_legacy_display_checkpoint();
        return;
    }
    native_legacy_object_size = display->getMetaClass()->getClassSize();
    native_legacy_parent_match = display->metaCast("IOMobileFramebufferLegacy") &&
                                 display->metaCast("IOMobileFramebuffer") && display->metaCast("IOService") ? 1 : 0;
    native_legacy_stage = 3;
    native_legacy_init_result = display->init();

    unsigned phase = 1;
    PE_parse_boot_argn("offline-legacy-phase", &phase, sizeof(phase));
    if (native_legacy_init_result && (phase == 2 || phase == 3 || phase == 4)) {
        // Retain the actual object until the normal lifecycle boundary (IOSurface root published by
        // bsd_autoconf); the late probe attaches it then.
        pendingLegacyDisplay = display;
        return;
    }
    display->release();
    native_legacy_released = 1;
    native_legacy_stage = 7;
    native_legacy_display_checkpoint();
}

// Late probe: load IOSurface, wait for the surface root, build the GOP framebuffer nub from the real
// firmware console memory and attach/start the owned display behind it. CPU path: no GPU handoff presenter.
void
native_legacy_display_late_probe(void)
{
    IOService *display = pendingLegacyDisplay;
    if (!display) {
        native_legacy_display_checkpoint();
        return;
    }
    pendingLegacyDisplay = nullptr;

    native_legacy_surface_status = OSKextLoadKextWithIdentifier("com.apple.iokit.IOSurface");
    OSDictionary *matching = OSDictionary::withCapacity(1);
    OSArray *names = nullptr;
    const OSObject *surfaceNames[] = {OSString::withCString("IOCoreSurfaceRoot"), OSString::withCString("IOSurfaceRoot")};
    if (matching && surfaceNames[0] && surfaceNames[1]) {
        names = OSArray::withObjects(surfaceNames, 2);
        if (names) {
            matching->setObject(gIONameMatchKey, names);
        }
    }
    IOService *surface = matching ? IOService::waitForMatchingService(matching, 5000000000ULL) : nullptr;
    native_legacy_surface_found = surface != nullptr;
    OSSafeReleaseNULL(surface);
    OSSafeReleaseNULL(names);
    OSSafeReleaseNULL(matching);

    PE_Video video = {};
    if (native_legacy_surface_status || !native_legacy_surface_found || PE_current_console(&video) ||
        !video.v_baseAddr || !video.v_width || !video.v_height || video.v_depth != 32 || video.v_rotate ||
        video.v_width > 16384 || video.v_height > 16384 || video.v_rowBytes < video.v_width * 4 ||
        video.v_rowBytes > UINT64_MAX / video.v_height) {
        native_legacy_display_checkpoint();
        return;
    }
    native_legacy_video_base = video.v_baseAddr;
    native_legacy_video_bytes = video.v_rowBytes * video.v_height;

    native_legacy_stage = 4;
    IOService *nub = new IOService;
    bool nubAttached = false, nubStarted = false, attached = false, started = false;
    IORegistryEntry *displayTreeParent = nullptr;
    bool dtAttached = false;
    IOService *parent = IOService::getResourceService();
    IODeviceMemory *memory = IODeviceMemory::withRange(video.v_baseAddr, video.v_rowBytes * video.v_height);
    OSArray *ranges = OSArray::withCapacity(1);
    if (nub && memory && ranges && parent && nub->init()) {
        ranges->setObject(memory);
        nub->setDeviceMemory(ranges);
        nub->setName("NativeGOPFramebuffer");
        nubAttached = nub->attach(parent);
        nubStarted = nubAttached && nub->start(parent);
    }
    if (nubStarted) {
        unsigned phase = 0;
        PE_parse_boot_argn("offline-legacy-phase", &phase, sizeof(phase));
        if (phase == 4) {
            displayTreeParent = IORegistryEntry::fromPath("/arm-io", gIODTPlane);
            const char type[] = "display-subsystem";
            OSData *data = OSData::withBytes(type, sizeof(type));
            if (displayTreeParent && data && nub->setProperty("device_type", data)) {
                nub->setName("gop-display", gIODTPlane);
                dtAttached = nub->attachToParent(displayTreeParent, gIODTPlane);
            }
            OSSafeReleaseNULL(data);
            native_legacy_dt_attached = dtAttached;
        }
        SInt32 score = 0;
        native_legacy_probe_match = (phase != 4 || dtAttached) && display->probe(nub, &score) == display ? 1 : 0;
        if (native_legacy_probe_match) {
            attached = display->attach(nub);
        }
        if (attached) {
            native_legacy_stage = 5;
            started = display->start(nub);
            native_legacy_start_result = started;
        }
        if (started) {
            activeLegacyDisplay = display;
            native_legacy_stage = 10;
        }
    }
    OSSafeReleaseNULL(memory);
    OSSafeReleaseNULL(ranges);
    native_legacy_display_checkpoint();
}

}
