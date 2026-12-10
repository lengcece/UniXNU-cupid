// SPDX-License-Identifier: BSD-2-Clause-Patent
// Cupid bring-up UFS console log. Every tick the early console ring (cupid-early-console.patch,
// 96 KiB, filled from the first printf) or, when the ring is absent, the BSD message buffer's
// tail is copied into the UFS log window opened by NativeUfs: block 0 is a plain-text header,
// blocks 1..32 are the last 128 KiB of console text in order (oldest first), so a boot that
// dies right after UFS starts still leaves its text on the medium.
// Reads back with: dd over the window + strings.
#include <IOKit/IOLib.h>
#include <kern/thread.h>
#include <string.h>

struct cupid_msgbuf {
    int magic;
    int size;
    int bufx;
    int bufr;
    char *bufc;
};
extern struct cupid_msgbuf *msgbufp;

// The early console ring lives in the kernel (osfmk/arm64/cupid_console_ring.h). A kernel built
// without the patch has neither symbol, so every use is guarded by its address.
extern unsigned cupid_console_ring_copy(char *, unsigned) __attribute__((weak_import));
extern unsigned cupid_console_ring_used(void) __attribute__((weak_import));

extern int native_ufs_log_open(uint64_t *, uint64_t *, const char **) __attribute__((weak_import));
extern int native_ufs_log_write(uint64_t, uint32_t, const void *) __attribute__((weak_import));
extern int native_ufs_log_sync(void) __attribute__((weak_import));

#define CUPID_LOG_TEXT_BLOCKS 32
#define CUPID_LOG_BLOCK 4096
#define CUPID_LOG_TEXT_BYTES (CUPID_LOG_TEXT_BLOCKS * CUPID_LOG_BLOCK)
#define MSG_MAGIC_VALUE 0x063061
// A refused open is retried every tenth tick: the first call can land before the store is up.
#define CUPID_LOG_OPEN_RETRY 10

volatile unsigned int boot_log_state, boot_log_rounds, boot_log_errors;
const char *volatile boot_log_open_refusal = "log not opened yet";
const char *volatile boot_log_source = "none";

static uint64_t log_region_blocks;
static IOLock *log_lock;
static uint8_t log_header[CUPID_LOG_BLOCK];
static uint8_t log_text[CUPID_LOG_TEXT_BYTES];
static unsigned log_open_tries;
static int log_last_stamp = -1, log_last_written = -1;

// Newest CUPID_LOG_TEXT_BYTES of the early console ring, oldest byte first, so the newest line
// ends up at the end of the region and `strings | tail` shows it.
static unsigned log_snapshot_ring(void)
{
    if (!&cupid_console_ring_copy || !&cupid_console_ring_used) return 0;
    unsigned used = cupid_console_ring_used();
    if (!used) return 0;
    if (used > CUPID_LOG_TEXT_BYTES) used = CUPID_LOG_TEXT_BYTES;
    memset(log_text, 0, sizeof log_text);
    unsigned got = cupid_console_ring_copy((char *) (log_text + (CUPID_LOG_TEXT_BYTES - used)), used);
    if (!got) return 0;
    boot_log_source = "ring";
    return got;
}

// Fallback: the BSD message buffer's tail, for a kernel without the ring.
static unsigned log_snapshot_msgbuf(void)
{
    struct cupid_msgbuf *m = msgbufp;
    const unsigned size = m ? (unsigned) m->size : 0;
    if (!m || m->magic != MSG_MAGIC_VALUE || !m->bufc || size == 0 ||
        size > 4u * 1024 * 1024) return 0;
    int bufx = m->bufx;
    int bufr = m->bufr;
    if (bufx < 0 || bufx > (int) size) bufx = 0;
    if (bufr < 0 || bufr > (int) size) bufr = 0;
    unsigned used = bufx >= bufr ? (unsigned) (bufx - bufr) : size - (unsigned) bufr + (unsigned) bufx;
    if (used > size) used = size;
    if (used > CUPID_LOG_TEXT_BYTES) used = CUPID_LOG_TEXT_BYTES;
    memset(log_text, 0, sizeof log_text);
    uint8_t *out = log_text + (CUPID_LOG_TEXT_BYTES - used);
    unsigned start = (used == 0) ? (unsigned) bufx : (unsigned) (bufx - (int) used);
    if (start > (unsigned) bufx && used) start = 0;   // wrapped past the end
    unsigned first = size - start;
    if (first > used) first = used;
    if (first) memcpy(out, m->bufc + start, first);
    if (used > first) memcpy(out + first, m->bufc, used - first);
    boot_log_source = "msgbuf";
    return used;
}

// Cheap change detector: a sample of the text plus its length. Skips a write when nothing new.
static int log_stamp(unsigned used)
{
    unsigned sum = used;
    const uint8_t *text = log_text + (CUPID_LOG_TEXT_BYTES - used);
    for (unsigned i = 0; i < used; i += 251) sum = sum * 33u + text[i];
    return (int) (used ^ sum) | (int) (sum << 1);
}

void boot_log_tick(unsigned now)
{
    (void) now;
    if (boot_log_state == 3) return;

    if (boot_log_state == 0) {
        if (!&native_ufs_log_open || !&native_ufs_log_write || !&native_ufs_log_sync) {
            boot_log_open_refusal = "ufs log not linked";
            boot_log_state = 3;
            return;
        }
        if (log_open_tries && (log_open_tries % CUPID_LOG_OPEN_RETRY)) {
            log_open_tries++;
            return;                                  // try again on the next round
        }
        log_open_tries++;
        uint64_t first = 0, blocks = 0;
        const char *why = "";
        if (native_ufs_log_open(&first, &blocks, &why) != 1 ||
            blocks < (uint64_t) (CUPID_LOG_TEXT_BLOCKS + 1)) {
            boot_log_open_refusal = why && why[0] ? why : "log open refused";
            boot_log_errors = boot_log_errors + 1;
            return;                                  // state stays 0: retried
        }
        log_region_blocks = blocks;
        if (!log_lock) log_lock = IOLockAlloc();
        boot_log_open_refusal = "open";
        boot_log_state = 2;
    }
    if (boot_log_state != 2) return;

    if (log_lock) IOLockLock(log_lock);
    unsigned used = log_snapshot_ring();
    if (!used) used = log_snapshot_msgbuf();
    if (!used) {
        if (log_lock) IOLockUnlock(log_lock);
        boot_log_open_refusal = "no console text";
        boot_log_errors = boot_log_errors + 1;
        return;
    }
    const int stamp = log_stamp(used);
    if (stamp == log_last_stamp) {
        if (log_lock) IOLockUnlock(log_lock);
        return;                                  // nothing new since the last flush
    }
    memset(log_header, 0, sizeof log_header);
    snprintf((char *) log_header, CUPID_LOG_BLOCK,
             "CUPIDKLOG2 rounds=%u errors=%u bytes=%u src=%s tries=%u\n"
             "text blocks 1..%u of the UFS log window, oldest first\n",
             boot_log_rounds, boot_log_errors, used, boot_log_source, log_open_tries,
             CUPID_LOG_TEXT_BLOCKS);
    int ok = native_ufs_log_write(0, 1, log_header) &&
             native_ufs_log_write(1, CUPID_LOG_TEXT_BLOCKS, log_text);
    if (ok) native_ufs_log_sync();
    if (ok) {
        boot_log_rounds = boot_log_rounds + 1;
        log_last_stamp = stamp;
        log_last_written = (int) used;
        boot_log_open_refusal = "writing";
    } else {
        boot_log_open_refusal = "UFS log write failed";
        boot_log_errors = boot_log_errors + 1;
    }
    if (log_lock) IOLockUnlock(log_lock);
}
