/* cupid-touchd: /dev/cupid-touch -> IOHID virtual touch screen.
 * Minimal form of zizhan's touch.c (BSD-2-Clause-Patent, qiumochen/UniXNU-zizhan).
 * Reads 24-byte struct cupid_touch samples from the kernel ST FTS driver and publishes them as a
 * built-in display-integrated digitizer service through IOHIDEventSystemClient.
 *
 * Built as an injected dylib (CUPID_TOUCH_DYLIB): the kernel appends
 * DYLD_INSERT_LIBRARIES=/private/var/ngpu/lib/libtouch.dylib to backboardd's environment, because
 * iOS 27 launchd ignores extra LaunchDaemons plists (the service cache is authoritative) and
 * zizhan proved virtual-HID creation works inside backboardd. The old standalone main() is kept
 * for local builds. Each lifecycle stage is written to /dev/cupid-touch so the kernel BootProgress
 * row shows how far the userspace bridge got (stage values are documented in wait_for_service()). */
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/types.h>
#include <sys/ioctl.h>

typedef struct __IOHIDEvent *IOHIDEventRef;
typedef struct __IOHIDEventSystemClient *IOHIDEventSystemClientRef;
typedef struct __IOHIDServiceClient *IOHIDServiceClientRef;

struct virtual_service_callbacks {
    uint64_t version;
    void (*notification)(void *target, void *refcon, IOHIDServiceClientRef service, uint32_t type, CFDictionaryRef property);
    Boolean (*setProperty)(void *target, void *refcon, IOHIDServiceClientRef service, CFStringRef key, CFTypeRef value);
    CFTypeRef (*copyProperty)(void *target, void *refcon, IOHIDServiceClientRef service, CFStringRef key);
    IOHIDEventRef (*copyEvent)(void *target, void *refcon, IOHIDServiceClientRef service, uint32_t type, IOHIDEventRef matching, uint32_t options);
    int (*setOutputEvent)(void *target, void *refcon, IOHIDServiceClientRef service, IOHIDEventRef event);
    CFTypeRef (*copyMatchingEvent)(void *target, void *refcon, IOHIDServiceClientRef service, CFDictionaryRef matching);
};

static IOHIDEventSystemClientRef (*pCreateWithType)(CFAllocatorRef, int, CFDictionaryRef);
static void (*pSchedule)(IOHIDEventSystemClientRef, dispatch_queue_t);
static IOHIDServiceClientRef (*pCreateService)(IOHIDEventSystemClientRef, CFDictionaryRef, const struct virtual_service_callbacks *, void *, void *);
static Boolean (*pRemoveService)(IOHIDServiceClientRef);
static Boolean (*pDispatch)(IOHIDServiceClientRef, IOHIDEventRef);
static IOHIDEventRef (*pCreateDigitizer)(CFAllocatorRef, uint64_t, uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, double, double, double, double, double, double, Boolean, Boolean, uint32_t);
static IOHIDEventRef (*pCreateFinger)(CFAllocatorRef, uint64_t, uint32_t, uint32_t, uint32_t, double, double, double, double, double, Boolean, Boolean, uint32_t);
static void (*pAppend)(IOHIDEventRef, IOHIDEventRef, uint32_t);
static void (*pSetInteger)(IOHIDEventRef, uint32_t, CFIndex);

#define HID_CLIENT_SIMPLE 4
#define HID_CLIENT_RATE_CONTROLLED 3
#define HID_PAGE_DIGITIZER 0x0d
#define HID_USAGE_TOUCH_SCREEN 0x04
#define DIGITIZER_HAND 3
#define DIGITIZER_RANGE 0x1
#define DIGITIZER_TOUCH 0x2
#define DIGITIZER_POSITION 0x4
#define DIGITIZER_FROM_EDGE_TIP 0x800
#define FIELD_IS_BUILT_IN 0x4
#define FIELD_DIGITIZER_DISPLAY_INTEGRATED 0xb0019
#define MAX_FINGERS 10
#define CUPID_TOUCH_IOC_SET_STAGE 0x80044301u /* Darwin _IOW('C', 1, int) */
#define EDGE_SIDE (16.0 / 375)
#define EDGE_TOP (16.0 / 812)
#define EDGE_BOTTOM (34.0 / 812)

#define TOUCH_DOWN 1
#define TOUCH_MOVE 2
#define TOUCH_UP 3
struct cupid_touch { uint64_t time; uint32_t type, finger, x, y; };

static struct { bool touching, edge; double x, y; } fingers[MAX_FINGERS];
static int g_fd = -1;
static bool g_dispatched, g_dispatch_refused;

static void say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void say(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    fprintf(stderr, "cupid-touchd: "); vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n"); fflush(stderr); va_end(ap);
}
/* Lifecycle stage visible on the kernel BootProgress touch row:
 * 1 device opened, 2 event-system client created, 3 virtual service returned,
 * 4 virtual service opened by event server, 5 first sample read, 6 first dispatch accepted;
 * -1 legacy missing-symbol marker, -21..-29 specific IOHID symbol missing,
 * -2 client creation stuck, -3 service never opened, -4 read failed,
 * -5 dispatch refused, -30 pthread start failed. Values 100+ are progress only. */
/* Independent diagnostic channel through __mac_syscall("AMFI", 0x43555044, int[2]).
 * This does not depend on opening /dev/cupid-touch, so a kernel stage change proves
 * the injected constructor actually ran even if every /dev open still fails. */
static int g_mark_aux;
static void cupid_mark(int value, int aux) {
    int pair[2] = { value, aux };
    (void)syscall(381, "AMFI", 0x43555044, pair);
}
static void stage(int value) {
    g_mark_aux = 0x20000 + (value & 0xff);
    cupid_mark(value, g_mark_aux);
    if (g_fd >= 0) {
        int ignored = ioctl(g_fd, CUPID_TOUCH_IOC_SET_STAGE, &value);
        (void)ignored;
    }
}
static CFNumberRef number(int value) { return CFNumberCreate(NULL, kCFNumberIntType, &value); }

struct service { CFMutableDictionaryRef properties; bool opened; };

static CFTypeRef service_copy_property(void *target, void *refcon, IOHIDServiceClientRef service, CFStringRef key) {
    (void)target; (void)service;
    const struct service *state = (const struct service *)refcon;
    if (!state || !state->properties) return NULL;
    CFTypeRef value = key ? CFDictionaryGetValue(state->properties, key) : NULL;
    return value ? CFRetain(value) : NULL;
}

static Boolean service_set_property(void *target, void *refcon, IOHIDServiceClientRef service, CFStringRef key, CFTypeRef value) {
    (void)target; (void)service;
    struct service *state = (struct service *)refcon;
    if (!state) return false;
    if (key && value && CFEqual(key, CFSTR("DeviceOpenedByEventSystem")) && CFGetTypeID(value) == CFBooleanGetTypeID()) {
        __atomic_store_n(&state->opened, CFBooleanGetValue(value), __ATOMIC_RELEASE);
    }
    return true;
}

static void service_notification(void *target, void *refcon, IOHIDServiceClientRef service, uint32_t type, CFDictionaryRef property) {
    (void)target; (void)refcon; (void)service; (void)type; (void)property;
}

static const struct virtual_service_callbacks callbacks = {
    .version = 2, .notification = service_notification, .setProperty = service_set_property, .copyProperty = service_copy_property,
};

static IOHIDServiceClientRef make_service_once(IOHIDEventSystemClientRef client) {
    struct service *made = calloc(1, sizeof(*made));
    if (!made) return NULL;
    CFMutableDictionaryRef props = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFMutableDictionaryRef pair = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFStringRef name = CFStringCreateWithCString(NULL, "Cupid ST FTS", kCFStringEncodingUTF8);
    CFNumberRef page = number(HID_PAGE_DIGITIZER), usage = number(HID_USAGE_TOUCH_SCREEN), zero = number(0);
    if (!props || !pair || !name || !page || !usage || !zero) {
        if (props) CFRelease(props); if (pair) CFRelease(pair); if (name) CFRelease(name);
        if (page) CFRelease(page); if (usage) CFRelease(usage); if (zero) CFRelease(zero); free(made); return NULL;
    }
    CFDictionarySetValue(pair, CFSTR("DeviceUsagePage"), page);
    CFDictionarySetValue(pair, CFSTR("DeviceUsage"), usage);
    CFArrayRef pairs = CFArrayCreate(NULL, (const void **)&pair, 1, &kCFTypeArrayCallBacks);
    if (!pairs) { CFRelease(props); CFRelease(pair); CFRelease(name); CFRelease(page); CFRelease(usage); CFRelease(zero); free(made); return NULL; }
    CFDictionarySetValue(props, CFSTR("PrimaryUsagePage"), page);
    CFDictionarySetValue(props, CFSTR("PrimaryUsage"), usage);
    CFDictionarySetValue(props, CFSTR("DeviceUsagePage"), page);
    CFDictionarySetValue(props, CFSTR("DeviceUsage"), usage);
    CFDictionarySetValue(props, CFSTR("DeviceUsagePairs"), pairs);
    CFDictionarySetValue(props, CFSTR("Built-In"), kCFBooleanTrue);
    CFDictionarySetValue(props, CFSTR("Transport"), CFSTR("SPI"));
    CFDictionarySetValue(props, CFSTR("Manufacturer"), CFSTR("Xiaomi"));
    CFDictionarySetValue(props, CFSTR("Product"), name);
    CFDictionarySetValue(props, CFSTR("VendorID"), zero);
    CFDictionarySetValue(props, CFSTR("ProductID"), zero);
    CFDictionarySetValue(props, CFSTR("DisplayIntegrated"), kCFBooleanTrue);
    made->properties = props;
    CFRelease(pair); CFRelease(pairs); CFRelease(name); CFRelease(page); CFRelease(usage); CFRelease(zero);
    IOHIDServiceClientRef service = pCreateService(client, props, &callbacks, NULL, made);
    if (!service) { free(made); return NULL; }
    stage(3);
    for (int i = 0; i < 50 && !__atomic_load_n(&made->opened, __ATOMIC_ACQUIRE); i++) usleep(100000);
    if (!__atomic_load_n(&made->opened, __ATOMIC_ACQUIRE)) {
        stage(-3);
        say("virtual digitizer not opened by event server; retrying");
        pRemoveService(service);
        CFRelease(service);
        return NULL;
    }
    stage(4);
    return service;
}

static void send_touch(IOHIDServiceClientRef screen, const struct cupid_touch *t) {
    uint32_t change = t->type == TOUCH_MOVE ? DIGITIZER_POSITION : DIGITIZER_RANGE | DIGITIZER_TOUCH;
    unsigned f = t->finger;
    if (f >= MAX_FINGERS || (t->type != TOUCH_DOWN && t->type != TOUCH_MOVE && t->type != TOUCH_UP) ||
        (t->type != TOUCH_DOWN && !fingers[f].touching)) return;
    fingers[f].touching = t->type != TOUCH_UP;
    double nx = (double)t->x / 65535.0, ny = (double)t->y / 65535.0;
    if (nx < 0) nx = 0; if (nx > 1) nx = 1;
    if (ny < 0) ny = 0; if (ny > 1) ny = 1;
    fingers[f].x = nx; fingers[f].y = ny;
    if (t->type == TOUCH_DOWN) {
        fingers[f].edge = nx < EDGE_SIDE || nx > 1.0 - EDGE_SIDE || ny < EDGE_TOP || ny > 1.0 - EDGE_BOTTOM;
        if (fingers[f].edge) say("edge down f=%u xy=%.3f,%.3f", f, nx, ny);
    }
    bool any = false;
    for (unsigned i = 0; i < MAX_FINGERS; i++) any |= fingers[i].touching;
    IOHIDEventRef hand = pCreateDigitizer(NULL, t->time, DIGITIZER_HAND, 0, 0, change & ~DIGITIZER_RANGE, 0,
        fingers[f].x, fingers[f].y, 0, 0, 0, 0, any, any, 0);
    if (!hand) return;
    pSetInteger(hand, FIELD_DIGITIZER_DISPLAY_INTEGRATED, 1);
    pSetInteger(hand, FIELD_IS_BUILT_IN, 1);
    for (unsigned i = 0; i < MAX_FINGERS; i++) {
        if (!fingers[i].touching && i != f) continue;
        uint32_t mask = (i == f ? change : 0) | (fingers[i].edge ? DIGITIZER_FROM_EDGE_TIP : 0);
        IOHIDEventRef finger = pCreateFinger(NULL, t->time, i + 1, i + 2, mask, fingers[i].x, fingers[i].y, 0,
            fingers[i].touching ? 1.0 : 0.0, 0, fingers[i].touching, fingers[i].touching, 0);
        if (!finger) { CFRelease(hand); return; }
        pSetInteger(finger, FIELD_DIGITIZER_DISPLAY_INTEGRATED, 1);
        pAppend(hand, finger, 0);
        CFRelease(finger);
    }
    if (!pDispatch(screen, hand)) {
        if (!g_dispatch_refused) { stage(-5); say("digitizer dispatch refused"); }
        g_dispatch_refused = true;
    } else if (!g_dispatched) {
        g_dispatched = true;
        stage(6);
    }
    CFRelease(hand);
}

static void release_contacts(IOHIDServiceClientRef screen, uint64_t now) {
    for (unsigned i = 0; i < MAX_FINGERS; i++) if (fingers[i].touching) {
        struct cupid_touch up = { now, TOUCH_UP, i, (uint32_t)(fingers[i].x * 65535), (uint32_t)(fingers[i].y * 65535) };
        send_touch(screen, &up);
    }
}

/* Create and keep re-making the digitizer on one event-system client until the event server
 * opens it. Unlike the first standalone version this keeps a fresh service in place and waits
 * while backboardd finishes bring-up; the stage writes expose where it is stuck. */
static IOHIDServiceClientRef wait_for_service(void) {
    static IOHIDEventSystemClientRef tried_clients[8];
    unsigned tried = 0;
    unsigned round = 0;
    const int types[] = { HID_CLIENT_SIMPLE, HID_CLIENT_RATE_CONTROLLED };
    for (;;) {
        for (unsigned ti = 0; ti < 2; ti++) {
            IOHIDEventSystemClientRef client = pCreateWithType(NULL, types[ti], NULL);
            if (!client) { stage(-2); usleep(500000); continue; }
            stage(2);
            dispatch_queue_t q = dispatch_queue_create("cupid.touch.hid", NULL);
            if (!q) { CFRelease(client); usleep(500000); continue; }
            pSchedule(client, q);
            /* Keep client and queue alive for the life of the service. */
            if (tried < sizeof(tried_clients) / sizeof(tried_clients[0])) tried_clients[tried++] = client;
            for (unsigned attempt = 1; attempt <= 12; attempt++) {
                IOHIDServiceClientRef service = make_service_once(client);
                if (service) {
                    if (round++ > 0) say("virtual digitizer opened after %u rounds", round);
                    return service;
                }
                usleep(500000);
            }
            CFRelease(client);
        }
        round++;
    }
}

static ssize_t read_touch_sample(struct cupid_touch *sample) {
    if (g_fd >= 0) return read(g_fd, sample, sizeof(*sample));
    for (;;) {
        /* Fallback: pop the same kernel queue directly through __mac_syscall("AMFI", 0x43555045). */
        int r = (int)syscall(381, "AMFI", 0x43555045, sample);
        if (r == 0) return sizeof(*sample);
        if (errno == EAGAIN || errno == EWOULDBLOCK) { usleep(1000); continue; }
        return -1;
    }
}

static void *touch_thread(void *unused) {
    (void)unused;
    int fd = -1, last_errno = 0;
    cupid_mark(-12, 3);
    /* zizhan/pong open their touch node O_RDONLY; O_RDWR/O_WRONLY was refused by the sandbox. */
    for (unsigned i = 0; i < 10 && fd < 0; i++) {
        fd = open("/dev/cupid-touch", O_RDONLY | O_CLOEXEC);
        if (fd < 0) {
            last_errno = errno;
            if (i == 0 || i == 9) cupid_mark(-12, 0x10000 + last_errno);
            usleep(200000);
        }
    }
    if (fd >= 0) {
        g_fd = fd;
        cupid_mark(-14, 4);
        stage(1);
        say("opened /dev/cupid-touch");
    } else {
        /* Opaque diagnostics still flow through __mac_syscall; keep booting the HID bridge. */
        cupid_mark(-15, 0x10000 + last_errno);
        say("open /dev/cupid-touch failed (%s); using syscall queue fallback", strerror(last_errno));
    }
    IOHIDServiceClientRef screen = wait_for_service();
    say("virtual digitizer created");
    struct cupid_touch sample; ssize_t n; unsigned count = 0;
    for (;;) {
        n = read_touch_sample(&sample);
        if (n < 0) { if (errno == EINTR) continue; stage(-4); say("read failed: %s", strerror(errno)); break; }
        if (n != (ssize_t)sizeof(sample)) continue;
        if (count == 0) stage(5);
        if (count++ < 12) say("sample type=%u f=%u xy=%u,%u", sample.type, sample.finger, sample.x, sample.y);
        if (sample.type >= TOUCH_DOWN && sample.type <= TOUCH_UP && sample.finger < MAX_FINGERS) send_touch(screen, &sample);
    }
    release_contacts(screen, 0);
    return NULL;
}

static void write_stage_marker(int value) {
    /* Always publish via __mac_syscall first so stage changes never depend on the device
     * node. Then try the legacy write path and corrected Darwin ioctl; if both opens fail,
     * record the pair of errno values in aux for BootProgress. */
    cupid_mark(value, g_mark_aux);
    int fd = open("/dev/cupid-touch", O_RDWR | O_CLOEXEC);
    if (fd >= 0) {
        ssize_t ignored = write(fd, &value, sizeof(value));
        (void)ignored;
        close(fd);
        return;
    }
    int first_errno = errno;
    fd = open("/dev/cupid-touch", O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        int ignored = ioctl(fd, CUPID_TOUCH_IOC_SET_STAGE, &value);
        (void)ignored;
        close(fd);
        return;
    }
    int second_errno = errno;
    g_mark_aux = first_errno * 1000 + second_errno;
    cupid_mark(value, g_mark_aux);
}

static void cupid_touch_start(void) {
    cupid_mark(-10, 1); /* constructor entered, independent of /dev access */
    write_stage_marker(-10);
    /* IOKit is already loaded in backboardd; avoid dlopen while dyld is still in constructors. */
    pCreateWithType = dlsym(RTLD_DEFAULT, "IOHIDEventSystemClientCreateWithType");
    pSchedule = dlsym(RTLD_DEFAULT, "IOHIDEventSystemClientScheduleWithDispatchQueue");
    pCreateService = dlsym(RTLD_DEFAULT, "IOHIDVirtualServiceClientCreateWithCallbacks");
    pRemoveService = dlsym(RTLD_DEFAULT, "IOHIDVirtualServiceClientRemove");
    pDispatch = dlsym(RTLD_DEFAULT, "IOHIDVirtualServiceClientDispatchEvent");
    pCreateDigitizer = dlsym(RTLD_DEFAULT, "IOHIDEventCreateDigitizerEvent");
    pCreateFinger = dlsym(RTLD_DEFAULT, "IOHIDEventCreateDigitizerFingerEvent");
    pAppend = dlsym(RTLD_DEFAULT, "IOHIDEventAppendEvent");
    pSetInteger = dlsym(RTLD_DEFAULT, "IOHIDEventSetIntegerValue");
#define NEED_IOHID(symbol, code) do { if (!(symbol)) { say("missing IOHID symbol " #symbol); write_stage_marker(code); return; } } while (0)
    NEED_IOHID(pCreateWithType, -21);
    NEED_IOHID(pSchedule, -22);
    NEED_IOHID(pCreateService, -23);
    NEED_IOHID(pRemoveService, -24);
    NEED_IOHID(pDispatch, -25);
    NEED_IOHID(pCreateDigitizer, -26);
    NEED_IOHID(pCreateFinger, -27);
    NEED_IOHID(pAppend, -28);
    NEED_IOHID(pSetInteger, -29);
#undef NEED_IOHID
    write_stage_marker(-11);
    pthread_t th;
    if (pthread_create(&th, NULL, touch_thread, NULL) != 0) { say("pthread_create failed"); write_stage_marker(-30); return; }
    pthread_detach(th);
}

#ifdef CUPID_TOUCH_DYLIB
__attribute__((constructor)) static void cupid_touch_ctor(void) { cupid_touch_start(); }
#else
int main(void) {
    cupid_touch_start();
    for (;;) pause();
    return 0;
}
#endif