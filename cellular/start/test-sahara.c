// SPDX-License-Identifier: GPL-2.0-only
/* Host replay of the patched protocol and probe, using synthetic images. */
#include <assert.h>
#include <stdatomic.h>
#include <stdio.h>
#include <sys/types.h>

typedef atomic_int atomic_t;
#define ATOMIC_INIT(value) (value)
#define atomic_set atomic_store
#define atomic_read atomic_load
#define EXPORT_SYMBOL_GPL(symbol)
struct device_driver;
struct attribute { unsigned mode; };
struct driver_attribute {
    struct attribute attr;
    ssize_t (*show)(struct device_driver *, char *);
    void *store;
};
#define __ATTR(name, mode, show, store) { { mode }, show, store }
#define ATTRIBUTE_GROUPS(name) static struct attribute **name##_groups = name##_attrs
#define sysfs_emit(out, ...) snprintf(out, 256, __VA_ARGS__)
#define DEFINE_MUTEX(name) int name
static void mutex_lock(int *m) { assert(!*m); *m = 1; }
static void mutex_unlock(int *m) { assert(*m); *m = 0; }
struct mhi_controller { const char *name; };
static const char *expected_name = "qcom/sdx55m/apps.mbn";
static void firmware_wait(void);

/* Keep the guard4 suite and its in-memory buffer / queue helpers. */
#define main guard4_vectors
#include "legacy.inc"
#undef main

struct mhi_device_id { unsigned driver_data; };
struct mhi_result { int transaction_status, dir; size_t bytes_xferd; };
static struct mhi_controller ctrl = { "qcom-sdx55m-alioth" };
static const struct mhi_device_id sbl = {0}, amss = {1};
static const struct mhi_device_id *nested;
static int prepares, prepare_status, nested_status;
static int scheduled, wakes;
static bool abort_preparing, abort_loading;
static int sahara_probe(struct mhi_device *, const struct mhi_device_id *);
static void firmware_wait(void)
{
    assert(!boot_lock);
    if (abort_loading)
        alioth_sahara_abort();
}
#define GFP_KERNEL 1
static void INIT_WORK(struct work_struct *item, void (*fn)(struct work_struct *))
{
    assert(item == &s.work && fn == sahara_work);
}
static void dev_set_drvdata(int *device, void *data)
{
    assert(device == &dev.dev && data == &s);
}
static void *dev_get_drvdata(int *device)
{
    assert(device == &dev.dev);
    return &s;
}
static void schedule_work(struct work_struct *item)
{
    assert(item == &s.work);
    scheduled++;
}
static void pm_wakeup_event(int *device, int timeout)
{
    assert(device == &dev.dev && timeout == 1000);
    wakes++;
}
static void *devm_kzalloc(int *device, size_t n, int flags)
{
    assert(device == &dev.dev && flags == GFP_KERNEL && (n == sizeof(s) || n == sizeof(buf)));
    return memset(n == sizeof(s) ? (void *)&s : (void *)buf, 0, n);
}
static int mhi_prepare_for_transfer(struct mhi_device *device)
{
    assert(device == &dev && !boot_lock);
    prepares++;
    if (nested) {
        const struct mhi_device_id *channel = nested;
        nested = NULL;
        nested_status = sahara_probe(device, channel);
    }
    if (abort_preparing)
        alioth_sahara_abort();
    return prepare_status;
}
#include "probe.inc"

static void fresh(void)
{
    assert(!boot_lock);
    memset(&boot, 0, sizeof(boot));
    /* New module lifetime in the host simulator only. */
    atomic_set(&boot_aborted, 0);
    abort_preparing = abort_loading = false;
    scheduled = wakes = 0;
    nested = NULL;
    prepares = nested_status = 0;
    requests = released = fail_queue = missing = prepare_status = 0;
    expected_name = images[6];
    dev.mhi_cntrl = &ctrl;
    init(false);
}

static void check_line(const char *line)
{
    char text[256];
    assert(sahara_groups[0] == &driver_attr_boot_status.attr && !sahara_groups[1]);
    assert(driver_attr_boot_status.attr.mode == 0400 && !driver_attr_boot_status.store);
    assert(driver_attr_boot_status.show(NULL, text) == (ssize_t)strlen(line));
    assert(!strcmp(text, line) && !boot_lock);
}

static void probe_counts(void)
{
    fresh();
    check_line("sbl=0 amss=0 requested=0000000000000000 ended=0000000000000000 "
               "last=0 unknown=0 error=none\n");
    ctrl.name = "different";
    assert(sahara_probe(&dev, &sbl) == -ENODEV && !boot.error && !queued);
    ctrl.name = "qcom-sdx55m-alioth";
    assert(sahara_probe(&dev, &amss) == -ENODEV && !prepares);
    prepare_status = -EIO;
    assert(sahara_probe(&dev, &sbl) == -EIO && !boot.sbl && !strcmp(boot.error, "probe"));
    assert(sahara_probe(&dev, &sbl) == -ENODEV && prepares == 1);
    fresh();
    fail_queue = 1;
    assert(sahara_probe(&dev, &sbl) == -EIO && !boot.sbl && !strcmp(boot.error, "queue"));
    assert(sahara_probe(&dev, &sbl) == -ENODEV && prepares == 1);
    fresh();
    nested = &amss;
    assert(!sahara_probe(&dev, &sbl) && nested_status == -ENODEV && prepares == 1);
    fresh();
    nested = &sbl;
    assert(!sahara_probe(&dev, &sbl) && queued == -65535 && !s.sync);
    assert(nested_status == -ENODEV && prepares == 1);
    assert(sahara_probe(&dev, &sbl) == -ENODEV && prepares == 1);
    nested = &amss;
    nested_status = 0;
    assert(!sahara_probe(&dev, &amss) && s.sync);
    assert(nested_status == -ENODEV && prepares == 2);
    assert(sahara_probe(&dev, &amss) == -ENODEV && prepares == 2);
    check_line("sbl=1 amss=1 requested=0000000000000000 ended=0000000000000000 "
               "last=0 unknown=0 error=none\n");
}

static void request64(u64 id, u64 off, u64 len)
{
    receive(0x12, 32);
    put_unaligned_le64(id, buf + 8);
    put_unaligned_le64(off, buf + 16);
    put_unaligned_le64(len, buf + 24);
}

static void work(int expected)
{
    queued = 0;
    sahara_work(&s.work);
    assert(queued == expected && !boot_lock);
    if (!expected)
        for (size_t i = 0; i < sizeof(buf); i++)
            assert(!buf[i]);
}

static void finish(u32 id, u32 status)
{
    receive(END_IMAGE, 16);
    put_unaligned_le32(id, buf + 8);
    put_unaligned_le32(status, buf + 12);
}

static void completions(void)
{
    fresh();
    init(true);
    struct mhi_result result = { .dir = DMA_FROM_DEVICE, .bytes_xferd = 48 };
    complete_packet(&dev, &result);
    assert(!s.tx && !s.status && s.count == 48 && scheduled == 1 && wakes == 1);
    result.dir = DMA_TO_DEVICE;
    complete_packet(&dev, &result);
    assert(s.tx && !s.status && scheduled == 2 && wakes == 1);
    /* A reset provides no meaningful direction. Ignore either stale value. */
    result.transaction_status = -ENOTCONN;
    result.bytes_xferd = 0;
    complete_packet(&dev, &result);
    assert(!s.tx && !s.count && s.status == -ENOTCONN && scheduled == 3 && wakes == 1);
    result.dir = DMA_FROM_DEVICE;
    complete_packet(&dev, &result);
    assert(!s.tx && scheduled == 4 && wakes == 1);
    work(0);
    assert(!boot.error);
}

/* Only simulated completions and generated patterns. Exercise the worker's
 * transitions between RX and TX, including the receive posted after RESET.
 * Do not re-probe or reset the mock between successive sync cycles. */
static void sync_completion(int dir, size_t length, int expected)
{
    struct mhi_result result = { .dir = dir, .bytes_xferd = length };
    int before = scheduled, awake = wakes;
    complete_packet(&dev, &result);
    assert(scheduled == before + 1 && wakes == awake + (dir == DMA_FROM_DEVICE));
    work(expected);
    assert(!boot.error && !s.fw && !requests && !released);
    /* The queued command prefix may remain, never the synthetic payload. */
    for (size_t i = expected > 0 ? (size_t)expected : 0; i < sizeof(buf); ++i)
        assert(!buf[i]);
}

static void sync_rounds(void)
{
    fresh();
    assert(!sahara_probe(&dev, &sbl) && !sahara_probe(&dev, &amss));
    int initial = relaxed;
    for (int round = 0; round < 3; ++round) {
        bool wide = round != 1;
        int prefix = wide ? 24 : 16;
        u32 stride = wide ? 64 : 52;
        u32 remaining = round == 1 ? SYNC_CHUNK + 16 : 2U << 20;
        receive(HELLO, 48);
        put_unaligned_le32(2, buf + 8);
        put_unaligned_le32(2, buf + 20);
        sync_completion(DMA_FROM_DEVICE, 48, 48);
        assert(s.state == SYNC && get_unaligned_le32(buf) == HELLO_RESP);
        sync_completion(DMA_TO_DEVICE, 48, -(int)sizeof(buf));
        begin_sync(wide, 0, stride);
        sync_completion(DMA_FROM_DEVICE, prefix, prefix);
        assert(s.state == TABLE && s.expected == stride);
        sync_completion(DMA_TO_DEVICE, prefix, -(int)sizeof(buf));
        memset(buf, 0, stride);
        if (wide)
            put_unaligned_le64(remaining, buf + 16);
        else
            put_unaligned_le32(remaining, buf + 8);
        sync_completion(DMA_FROM_DEVICE, stride, prefix);
        while (remaining) {
            assert(s.state == PAYLOAD);
            u32 amount = s.expected;
            assert(amount && amount != 16 && amount <= SYNC_CHUNK && amount <= remaining);
            sync_completion(DMA_TO_DEVICE, prefix, -(int)sizeof(buf));
            memset(buf, 0x31 + round, amount);
            remaining -= amount;
            sync_completion(DMA_FROM_DEVICE, amount, remaining ? prefix : 8);
        }
        assert(s.state == WAIT_RESET && get_unaligned_le32(buf) == RESET);
        for (size_t i = 0; i < ARRAY_SIZE(s.region); ++i)
            assert(!s.region[i].base && !s.region[i].size);
        sync_completion(DMA_TO_DEVICE, 8, -(int)sizeof(buf));
        receive(RESET_RESP, 8);
        sync_completion(DMA_FROM_DEVICE, 8, -(int)sizeof(buf));
        assert(s.state == IDLE && relaxed == initial + round + 1);
        assert(prepares == 2 && boot.sbl == 1 && boot.amss == 1);
    }
}

static void complete_set(void)
{
    fresh();
    assert(!sahara_probe(&dev, &sbl));
    u64 seen = 0;
    for (u32 id = 0; id < ARRAY_SIZE(images); id++) {
        if (!images[id])
            continue;
        expected_name = images[id];
        assert(hello(0) == 48);
        request64(id, 11, 150000);
        for (int off = 11; off < 150011;) {
            int count = min(65535, 150011 - off);
            work(count);
            assert(!memcmp(buf, fwdata + off, count));
            off += count;
            s.tx = true;
        }
        work(-65535);
        assert(boot.ended == seen && boot.last == id);
        seen |= BIT_ULL(id);
        assert(boot.requested == seen && !boot.error && !boot.unknown);
        request(id, sizeof(fwdata) - 1, 1);
        work(1);
        assert(buf[0] == fwdata[sizeof(fwdata) - 1]);
        s.tx = true;
        work(-65535);
        finish(id, 0);
        work(8);
        assert(get_unaligned_le32(buf) == DONE && boot.ended == seen && !s.fw);
        s.tx = true;
        work(-65535);
        receive(DONE_RESP, 12);
        put_unaligned_le32(id == 42, buf + 8);
        work(id == 42 ? 0 : -65535);
        assert(s.state == (id == 42 ? FINISHED : IDLE));
    }
    assert(requests == 17 && released == 17 && !boot.error && !boot.amss);
    assert(!sahara_probe(&dev, &amss));
    assert(boot.amss == 1 && boot.sbl == 1 && boot.ended == seen && boot.requested == seen);
}

static void abort_paths(void)
{
    fresh();
    mutex_lock(&boot_lock);
    alioth_sahara_abort();
    alioth_sahara_abort();
    mutex_unlock(&boot_lock);
    assert(sahara_probe(&dev, &sbl) == -ENODEV && !prepares);
    assert(hello(0) == 48);
    request64(6, 0, 1);
    work(0);
    assert(!requests);

    fresh();
    abort_preparing = true;
    assert(sahara_probe(&dev, &sbl) == -ESHUTDOWN && !queued && !boot.sbl);
    assert(sahara_probe(&dev, &sbl) == -ENODEV && prepares == 1);

    fresh();
    assert(!sahara_probe(&dev, &sbl) && hello(0) == 48);
    abort_loading = true;
    request64(6, 0, 65536);
    work(0);
    assert(requests == 1 && released == 1 && !s.left && !s.fw);
    assert(sahara_probe(&dev, &amss) == -ENODEV && prepares == 1);

    fresh();
    assert(!sahara_probe(&dev, &sbl) && hello(0) == 48);
    request64(6, 0, 65536);
    work(65535);
    assert(s.left == 1);
    alioth_sahara_abort();
    s.tx = true;
    work(0);
    assert(released == 1 && !s.left && !s.fw);

    fresh();
    assert(!sahara_probe(&dev, &sbl) && hello(0) == 48);
    request64(63, 0, 1);
    work(0);
    assert(!strcmp(boot.error, "image_id"));
    assert(sahara_probe(&dev, &amss) == -ENODEV && prepares == 1);
}

static void invalid_read(void)
{
    u64 ids[] = {0, 1, 19, 63, 64, BIT_ULL(32) | 6, U64_MAX};
    for (unsigned i = 0; i < ARRAY_SIZE(ids); i++) {
        fresh();
        assert(hello(0) == 48);
        request64(ids[i], 0, 1);
        work(0);
        assert(!requests && !boot.last && !boot.requested && !strcmp(boot.error, "image_id"));
        assert(boot.unknown == (ids[i] < 64 ? ids[i] : 0));
    }
    u64 limits[][2] = {
        {0, 0}, {BIT_ULL(32) + 1, 1}, {1, BIT_ULL(32) + 1}, {U64_MAX, 2},
        {1, U64_MAX}, {sizeof(fwdata), 1}, {sizeof(fwdata) - 1, 2},
    };
    for (unsigned i = 0; i < ARRAY_SIZE(limits); i++) {
        fresh();
        assert(hello(0) == 48);
        request64(6, limits[i][0], limits[i][1]);
        work(0);
        assert(!s.fw && !boot.ended && !strcmp(boot.error, "range"));
    }
    for (unsigned n = 8; n <= 40; n++) {
        if (n == 32)
            continue;
        fresh();
        assert(hello(0) == 48);
        receive(READ_DATA64, n);
        work(0);
        assert(!requests && !strcmp(boot.error, "protocol"));
    }
    fresh();
    init(true);
    assert(hello(0) == 48);
    request64(6, 0, 1);
    work(0);
    assert(!requests && !strcmp(boot.error, "protocol"));
}

static void failures(void)
{
    fresh();
    assert(hello(0) == 48);
    missing = 1;
    request64(6, 1, 1);
    work(8);
    assert(get_unaligned_le32(buf) == RESET && !s.fw && requests == 1);
    receive(RESET_RESP, 8);
    work(0);
    assert(s.state == FINISHED);
    check_line("sbl=0 amss=0 requested=0000000000000040 ended=0000000000000000 "
               "last=6 unknown=0 error=missing\n");
    fresh();
    assert(hello(0) == 48);
    request64(6, 1, 1);
    work(1);
    finish(6, 7);
    work(0);
    assert(!s.fw && !boot.ended && !strcmp(boot.error, "end_image"));
    for (unsigned n = 8; n <= 16; n += 4) {
        fresh();
        assert(hello(0) == 48);
        request64(6, 1, 1);
        work(1);
        finish(6, 0);
        work(8);
        receive(DONE_RESP, n);
        if (n == 12)
            put_unaligned_le32(2, buf + 8);
        work(0);
        assert(!strcmp(boot.error, "protocol"));
    }
    fresh();
    s.status = -ENOTCONN;
    work(0);
    assert(!boot.error);
    s.status = -EIO;
    work(0);
    assert(!strcmp(boot.error, "transfer"));
    init(false);
    assert(hello(0) == 48);
    request64(6, 0, 1);
    fail_queue = 1;
    work(1);
    assert(!strcmp(boot.error, "transfer") && !s.fw);
}

int main(void)
{
    assert(!guard4_vectors());
    probe_counts();
    completions();
    sync_rounds();
    complete_set();
    abort_paths();
    invalid_read();
    failures();
    puts("PASS guard4, 17 images, READ_DATA64, DONE_RESP, boot_status");
    return 0;
}
