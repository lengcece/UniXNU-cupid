/* cupid-touchd: /dev/cupid-touch -> IOHID virtual touch screen.
 * Minimal standalone form of zizhan's touch.c (BSD-2-Clause-Patent, qiumochen/UniXNU-zizhan).
 * Reads 24-byte struct cupid_touch samples from the kernel ST FTS driver and publishes them as a
 * built-in display-integrated digitizer service through IOHIDEventSystemClient. */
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
#define EDGE_SIDE (16.0 / 375)
#define EDGE_TOP (16.0 / 812)
#define EDGE_BOTTOM (34.0 / 812)

#define TOUCH_DOWN 1
#define TOUCH_MOVE 2
#define TOUCH_UP 3
struct cupid_touch { uint64_t time; uint32_t type, finger, x, y; };

static struct { bool touching, edge; double x, y; } fingers[MAX_FINGERS];

static void say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void say(const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    fprintf(stderr, "cupid-touchd: "); vfprintf(stderr, fmt, ap);
    fprintf(stderr, "\n"); fflush(stderr); va_end(ap);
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
    for (int i = 0; i < 50 && !__atomic_load_n(&made->opened, __ATOMIC_ACQUIRE); i++) usleep(100000);
    if (!__atomic_load_n(&made->opened, __ATOMIC_ACQUIRE)) {
        pRemoveService(service);
        CFRelease(service);
        return NULL;
    }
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
        static unsigned failures;
        if (failures++ < 5) say("digitizer dispatch refused");
    }
    CFRelease(hand);
}

static void release_contacts(IOHIDServiceClientRef screen, uint64_t now) {
    for (unsigned i = 0; i < MAX_FINGERS; i++) if (fingers[i].touching) {
        struct cupid_touch up = { now, TOUCH_UP, i, (uint32_t)(fingers[i].x * 65535), (uint32_t)(fingers[i].y * 65535) };
        send_touch(screen, &up);
    }
}

static IOHIDServiceClientRef wait_for_service(void) {
    IOHIDEventSystemClientRef client = NULL;
    IOHIDServiceClientRef screen = NULL;
    unsigned attempt = 0;
    const int types[] = { HID_CLIENT_SIMPLE, HID_CLIENT_RATE_CONTROLLED };
    while (!screen) {
        int type = types[attempt++ & 1];
        client = pCreateWithType(NULL, type, NULL);
        if (!client) { usleep(500000); continue; }
        dispatch_queue_t q = dispatch_queue_create("cupid.touch.hid", NULL);
        if (!q) { CFRelease(client); usleep(500000); continue; }
        pSchedule(client, q);
        dispatch_release(q);
        IOHIDServiceClientRef made = make_service_once(client);
        if (!made) { CFRelease(client); usleep(500000); continue; }
        /* wait for the event server to open it; if not opened, the next client retries */
        usleep(200000);
        if (attempt <= 20 || (attempt % 100) == 0) say("service attempt %u", attempt);
        screen = made;
    }
    return screen;
}

static void *touch_thread(void *unused) {
    (void)unused;
    int fd = -1;
    for (unsigned i = 0; i < 300 && fd < 0; i++) { fd = open("/dev/cupid-touch", O_RDONLY); if (fd < 0) usleep(200000); }
    if (fd < 0) { say("open /dev/cupid-touch failed: %s", strerror(errno)); return NULL; }
    say("opened /dev/cupid-touch");
    IOHIDServiceClientRef screen = wait_for_service();
    say("virtual digitizer created");
    struct cupid_touch sample; ssize_t n; unsigned count = 0;
    for (;;) {
        n = read(fd, &sample, sizeof(sample));
        if (n < 0) { if (errno == EINTR) continue; say("read failed: %s", strerror(errno)); break; }
        if (n != (ssize_t)sizeof(sample)) continue;
        if (count++ < 12) say("sample type=%u f=%u xy=%u,%u", sample.type, sample.finger, sample.x, sample.y);
        if (sample.type >= TOUCH_DOWN && sample.type <= TOUCH_UP && sample.finger < MAX_FINGERS) send_touch(screen, &sample);
    }
    release_contacts(screen, 0);
    return NULL;
}

int main(void) {
    void *iokit = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_NOW | RTLD_GLOBAL);
    if (!iokit) say("IOKit dlopen: %s", dlerror());
    pCreateWithType = dlsym(RTLD_DEFAULT, "IOHIDEventSystemClientCreateWithType");
    pSchedule = dlsym(RTLD_DEFAULT, "IOHIDEventSystemClientScheduleWithDispatchQueue");
    pCreateService = dlsym(RTLD_DEFAULT, "IOHIDVirtualServiceClientCreateWithCallbacks");
    pRemoveService = dlsym(RTLD_DEFAULT, "IOHIDVirtualServiceClientRemove");
    pDispatch = dlsym(RTLD_DEFAULT, "IOHIDVirtualServiceClientDispatchEvent");
    pCreateDigitizer = dlsym(RTLD_DEFAULT, "IOHIDEventCreateDigitizerEvent");
    pCreateFinger = dlsym(RTLD_DEFAULT, "IOHIDEventCreateDigitizerFingerEvent");
    pAppend = dlsym(RTLD_DEFAULT, "IOHIDEventAppendEvent");
    pSetInteger = dlsym(RTLD_DEFAULT, "IOHIDEventSetIntegerValue");
    if (!pCreateWithType || !pSchedule || !pCreateService || !pDispatch || !pCreateDigitizer || !pCreateFinger || !pAppend || !pSetInteger) {
        say("missing IOHID symbol (create=%p schedule=%p service=%p dispatch=%p digitizer=%p finger=%p append=%p set=%p)",
            pCreateWithType, pSchedule, pCreateService, pDispatch, pCreateDigitizer, pCreateFinger, pAppend, pSetInteger);
        return 1;
    }
    pthread_t th;
    if (pthread_create(&th, NULL, touch_thread, NULL) != 0) { say("pthread_create failed"); return 1; }
    pthread_detach(th);
    for (;;) pause();
    return 0;
}
