// SPDX-License-Identifier: GPL-2.0-only
/* Compile the actual IPCR state machine against synthetic frames only. */
#include <assert.h>
#include <errno.h>
#include <linux/qrtr.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define ALIGN(x, n) (((x) + (n) - 1) & ~((n) - 1))
#define fallthrough __attribute__((fallthrough))
#define memzero_explicit(p, n) memset(p, 0, n)

static u16 get_unaligned_le16(const u8 *p)
{
    return p[0] | p[1] << 8;
}

static u32 get_unaligned_le32(const u8 *p)
{
    return get_unaligned_le16(p) | (u32)get_unaligned_le16(p + 2) << 16;
}

static void put_unaligned_le32(u32 n, u8 *p)
{
    for (int i = 0; i < 4; ++i)
        p[i] = n >> (8 * i);
}

#include "ipcr-wire.h"

enum { MODEM = 42, ROUTER = 8, CARD = 11, MODE = 2, NETWORK = 3 };
static struct ipcr_session s;
static u8 tx[TX_MAX], storage[32 + REPLY_MAX + 8];
/* A non-aligned DMA input checks that all integer reads are byte-safe. */
static u8 *const rx = storage + 1;
static const u8 empty[] = {
    2, 4, 0, 0, 0, 0, 0,                     /* success */
    16, 21, 0, 255, 255, 255, 255, 255, 255, 255, 255, 2,
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,      /* two empty slots */
};
static const u8 online[] = {1, 1, 0, 0, 2, 4, 0, 0, 0, 0, 0};

static void reset(void)
{
    memset(&s, 0, sizeof(s));
    memset(tx, 0xa5, sizeof(tx));
}

/* These packers are independent of the driver's transmit helper. */
static void words(u8 *p, const u32 *in, size_t n)
{
    for (size_t i = 0; i < n; ++i)
        put_unaligned_le32(in[i], p + i * 4);
}

static u32 frame(u32 kind, u32 node, u32 port, u32 dest, bool ack, u32 n)
{
    const u32 hdr[] = {1, kind, node, port, ack, n, 1, dest};
    assert(32 + ALIGN(n, 4) < sizeof(storage));
    words(rx, hdr, 8);
    memset(rx + 32, 0, ALIGN(n, 4));
    return 32 + ALIGN(n, 4);
}

static int server(u32 cmd, u32 service, u32 version_instance, u32 node, u32 port)
{
    const u32 fields[] = {cmd, service, version_instance, node, port};
    u32 n = frame(cmd, ROUTER, QRTR_PORT_CTRL, QRTR_PORT_CTRL, false, 20);
    words(rx + 32, fields, 5);
    return ipcr_receive(&s, rx, n, tx);
}

static void announce(u32 service, u32 node, u32 port)
{
    assert(!server(4, service, 1, node, port));
}

static void peers(u32 node)
{
    announce(CARD, node, 81);
    announce(MODE, node, 82);
    announce(NETWORK, node, 83);
}

static int send_cmd(u8 service, u16 txn, u16 message)
{
    const u8 q[] = {service, 0, txn, txn >> 8, message, message >> 8, 0, 0};
    return ipcr_request(&s, q, tx);
}

static u32 answer(const u8 *tlvs, u16 size, bool ack)
{
    const u8 body[] = {2, s.txn, s.txn >> 8, s.message, s.message >> 8, size, size >> 8};
    u32 len = frame(1, s.node, s.ports[s.index], 0x4000 + s.index, ack, 7 + size);
    memcpy(rx + 32, body, 7);
    if (tlvs)
        memcpy(rx + 39, tlvs, size);
    return len;
}

static void reply(const u8 *tlvs, u16 size)
{
    assert(s.active);
    u32 len = answer(tlvs, size, false);
    assert(!ipcr_receive(&s, rx, len, tx));
    assert(!s.active && s.length == 7U + size && !memcmp(s.reply, rx + 32, s.length));
}

static void expect_hello(u32 to)
{
    u8 check[52];
    const u32 data[] = {1, 2, 1, 0xfffffffe, 0, 20, to, 0xfffffffe, 2, 0, 0, 0, 0};
    words(check, data, 13);
    assert(!memcmp(tx, check, sizeof(check)));
}

static void handshake(void)
{
    reset();
    assert(ipcr_hello(tx, QRTR_NODE_BCAST) == 52);
    expect_hello(0xffffffff);
    u32 n = frame(2, MODEM, QRTR_PORT_CTRL, QRTR_PORT_CTRL, false, 20);
    put_unaligned_le32(2, rx + 32);
    put_unaligned_le32(0xffffffff, rx + 24);
    for (u32 cut = 0; cut < n; cut++)
        assert(!ipcr_receive(&s, rx, cut, tx) && !s.hellos);
    assert(ipcr_receive(&s, rx, n, tx) == 52);
    expect_hello(MODEM);
    assert(!ipcr_receive(&s, rx, n, tx)); /* no HELLO loop */

    /* QRTR's shorter header is wire version 3, with four optional bytes. */
    u8 short_hdr[] = {3, 2, 0, 4, 4, 0, 0, 0, ROUTER, 0, 254, 255, 255, 255, 255, 255,
                      0xa1, 0xb2, 0xc3, 0xd4, 2, 0, 0, 0};
    reset();
    assert(ipcr_receive(&s, short_hdr, sizeof(short_hdr), tx) == 52);
    expect_hello(ROUTER);
    reset();
    short_hdr[0] = 2;
    assert(!ipcr_receive(&s, short_hdr, sizeof(short_hdr), tx));
    short_hdr[0] = 3;
    short_hdr[3] = 255;
    assert(!ipcr_receive(&s, short_hdr, sizeof(short_hdr), tx) && !s.hellos);
    n = frame(2, MODEM, 42, QRTR_PORT_CTRL, false, 4);
    rx[32] = 2;
    assert(!ipcr_receive(&s, rx, n, tx) && !s.hellos);
    put_unaligned_le32(0xffff, rx + 12);
    assert(ipcr_receive(&s, rx, n, tx) == 52);
    expect_hello(MODEM);
    rx[32] = 3;
    assert(!ipcr_receive(&s, rx, n, tx));
    for (int cmd = 3; cmd <= 8; cmd += 5) {
        rx[4] = rx[32] = cmd;
        assert(ipcr_receive(&s, rx, n, tx) == -ENOTCONN);
    }
    rx[4] = rx[32] = 4;
    assert(ipcr_receive(&s, rx, n, tx) == -EPROTO);
    puts("PASS HELLO, v1/v3 framing, malformed packets and disconnect");
}

static void routes(void)
{
    u32 ports[SERVICES], node;
    reset();
    announce(1, MODEM, 50);
    announce(CARD, HOST_NODE, 50);
    announce(CARD, QRTR_NODE_BCAST, 50);
    announce(CARD, MODEM, QRTR_PORT_CTRL);
    announce(CARD, MODEM, 0);
    assert(!s.count);
    announce(CARD, MODEM, 81);
    announce(CARD, MODEM, 81);
    announce(MODE, MODEM, 82);
    announce(NETWORK, 9, 83);
    assert(s.count == 3 && send_cmd(CARD, 1, 0x2f) == -EAGAIN);
    /* Announcement router and actual service node are distinct. */
    assert(!server(4, NETWORK, 0x101, MODEM, 91));
    assert(!server(4, NETWORK, 0x102, MODEM, 92));
    assert(ipcr_choose(&s, &node, ports) == -EADDRNOTAVAIL);
    assert(!server(4, NETWORK, 7, MODEM, 83));
    assert(ipcr_choose(&s, &node, ports) == 1 && node == MODEM && ports[NAS] == 83);
    assert(send_cmd(CARD, 1, 0x2f) == 40);
    assert(!server(5, NETWORK, 0x101, MODEM, 91));
    assert(server(5, NETWORK, 7, MODEM, 83) == -ESTALE);
    reset();
    peers(0);
    assert(ipcr_choose(&s, &node, ports) == 1 && node == 0);
    peers(MODEM);
    assert(ipcr_choose(&s, &node, ports) == -EADDRNOTAVAIL);
    assert(server(4, NETWORK, 1, MODEM, 81) == -ESTALE);
    reset();
    for (u32 i = 0; i < MAX_ROUTES; ++i)
        announce(CARD, MODEM, 300 + i);
    assert(server(4, CARD, 1, MODEM, 299) == -ENOSPC);
    puts("PASS service ownership, instance selection, ambiguity, deletion and capacity");
}

static void policy(void)
{
    reset();
    peers(MODEM);
    u8 q[] = {11, 0, 1, 0, 47, 0, 0, 0};
    assert(send_cmd(CARD, 0, 47) == -EINVAL);
    for (int i = 0; i < 8; ++i) {
        if (i != 1 && i != 6 && i != 7)
            continue;
        q[i] = 1;
        assert(ipcr_request(&s, q, tx) == -EINVAL);
        q[i] = 0;
    }
    /* Exhaust the ID space with the scan gates satisfied. No other
     * operation can be put on the wire, even for a valid service. */
    for (unsigned service = 0; service < 256; ++service) {
        if (service != CARD && service != MODE && service != NETWORK)
            assert(send_cmd(service, 1, 0x2f) == -EINVAL);
    }
    const u8 services[] = {CARD, MODE, NETWORK};
    unsigned accepted = 0;
    for (unsigned k = 0; k < sizeof(services); ++k) {
        for (unsigned id = 0; id <= UINT16_MAX; ++id) {
            bool allowed = k == UIM ? id == 47 : k == DMS ? id == 45 :
                           id == 32 || id == 33 || id == 36 || id == 79;
            s.empty = s.online = true;
            int ret = send_cmd(services[k], 1, id);
            if (!allowed) {
                assert(ret == -EINVAL && !s.requests);
                continue;
            }
            assert(ret == 40 && s.requests == 1 && s.active);
            u8 expect[40] = {};
            const u32 hdr[] = {1, 1, 1, 0x4000 + k, 0, 7, MODEM, 81 + k};
            words(expect, hdr, 8);
            expect[33] = 1;
            expect[35] = id;
            assert(!memcmp(tx, expect, sizeof(expect)));
            ++accepted;
            reset();
            peers(MODEM);
        }
    }
    assert(accepted == 6);
    puts("PASS six header-only queries across 196608 service/message combinations");
}

static void gates(void)
{
    reset();
    peers(MODEM);
    assert(send_cmd(NETWORK, 1, 33) == -EPERM);
    assert(send_cmd(CARD, 1, 47) == 40);
    assert(send_cmd(MODE, 2, 45) == -EBUSY);
    reply(empty, sizeof(empty));
    assert(s.empty && !s.online && send_cmd(NETWORK, 2, 33) == -EPERM);
    assert(send_cmd(MODE, 2, 45) == 40);
    reply(online, sizeof(online));
    assert(s.online && send_cmd(CARD, 3, 47) == 40 && !s.empty);
    ipcr_clear(&s); /* host dropped a transaction after its deadline */
    assert(send_cmd(NETWORK, 4, 33) == -EPERM && send_cmd(CARD, 3, 47) == -EINVAL);
    const int altered[] = {3, 5, 8, 18, 19, 24, 25, 30};
    for (unsigned i = 0; i < sizeof(altered) / sizeof(*altered); i++) {
        u8 invalid[sizeof(empty)];
        memcpy(invalid, empty, sizeof(invalid));
        invalid[altered[i]] ^= 1; /* failed result, count, presence or application */
        assert(send_cmd(CARD, s.txn + 1, 47) == 40);
        reply(invalid, sizeof(invalid));
        assert(!s.empty && send_cmd(NETWORK, s.txn + 1, 33) == -EPERM);
    }
    reset();
    peers(MODEM);
    assert(send_cmd(CARD, 1, 47) == 40);
    reply(empty, sizeof(empty));
    assert(send_cmd(MODE, 2, 45) == 40);
    reply(online, sizeof(online));
    assert(send_cmd(MODE, 3, 45) == 40 && !s.online);
    u8 low_power[sizeof(online)];
    memcpy(low_power, online, sizeof(online));
    low_power[3] = 1;
    reply(low_power, sizeof(low_power));
    assert(!s.online && send_cmd(NETWORK, 4, 33) == -EPERM);
    assert(send_cmd(MODE, 4, 45) == 40);
    reply(online, sizeof(online));
    assert(send_cmd(NETWORK, 5, 33) == 40 && s.scanned);
    const u8 scan[] = {2, 4, 0, 0, 0, 0, 0, 16, 2, 0, 0, 0};
    reply(scan, sizeof(scan));
    ipcr_clear(&s);
    assert(!s.active && !s.length && !memcmp(s.reply, (u8[REPLY_MAX]){}, REPLY_MAX));
    assert(send_cmd(NETWORK, 6, 33) == -EPERM && s.requests == 5 && s.responses == 5);
    puts("PASS no-card and online gates, prerequisite refresh, timeout, one scan and clear");
}

static void validity(void)
{
    /* An optional UIM card-validity array refines the two absent states. */
    static const u8 maps[][6] = {
        {18, 3, 0, 2, 1, 0}, /* slot two still initializing */
        {18, 3, 0, 2, 2, 1}, /* invalid status */
        {18, 2, 0, 1, 1},    /* mismatched slot count */
        {18, 3, 0, 1, 1, 1}, /* extra byte */
        {18, 3, 0, 2, 1, 1},
    };
    u8 fields[sizeof(empty) + 12];
    reset();
    peers(MODEM);
    assert(send_cmd(MODE, 1, 45) == 40);
    reply(online, sizeof(online));
    memcpy(fields, empty, sizeof(empty));
    for (unsigned i = 0; i < sizeof(maps) / sizeof(*maps); ++i) {
        memcpy(fields + sizeof(empty), maps[i], sizeof(*maps));
        assert(send_cmd(CARD, s.txn + 1, 47) == 40);
        reply(fields, sizeof(empty) + 3 + maps[i][1]);
        if (i < 4)
            assert(!s.empty && send_cmd(NETWORK, s.txn + 1, 33) == -EPERM);
    }
    assert(s.empty);
    memcpy(fields + sizeof(empty) + 6, maps[4], 6);
    assert(send_cmd(CARD, s.txn + 1, 47) == 40);
    reply(fields, sizeof(fields));
    assert(!s.empty && send_cmd(NETWORK, s.txn + 1, 33) == -EPERM);
    assert(send_cmd(CARD, s.txn + 1, 47) == 40);
    reply(fields, sizeof(empty) + 6);
    assert(send_cmd(NETWORK, s.txn + 1, 33) == 40 && s.active);
    ipcr_clear(&s); /* A timed-out scan still used this boot's only attempt. */
    assert(!s.active && s.scanned && send_cmd(NETWORK, s.txn + 1, 33) == -EPERM);
    puts("PASS optional UIM validity, count, values and duplicates");
}

static void matching(void)
{
    reset();
    peers(MODEM);
    assert(send_cmd(NETWORK, 0x1234, 79) == 40);
    assert(tx[33] == 0x34 && tx[34] == 0x12);
    const int flipped[] = {8, 12, 24, 28, 32, 33, 34, 35, 36};
    u32 n = answer(NULL, 0, false);
    for (unsigned i = 0; i < sizeof(flipped) / sizeof(*flipped); ++i) {
        rx[flipped[i]] ^= 1;
        assert(!ipcr_receive(&s, rx, n, tx) && s.active && !s.responses);
        rx[flipped[i]] ^= 1;
    }
    ipcr_clear(&s);
    assert(send_cmd(NETWORK, 0x1235, 79) == 40);
    assert(!ipcr_receive(&s, rx, n, tx) && s.active); /* stale reply */
    u8 short_reply[] = {3, 1, 1, 0, 14, 0, 0, 0, MODEM, 0, 83, 0, 1, 0, 2, 64,
                        2, 0x35, 0x12, 79, 0, 7, 0, 2, 4, 0, 1, 0, 0x4a, 0, 0, 0};
    assert(ipcr_receive(&s, short_reply, sizeof(short_reply), tx) == 52);
    assert(!s.active && s.responses == 1 && s.length == 14);
    assert(!memcmp(s.reply, short_reply + 16, s.length));
    const u32 ack[] = {1, 7, 1, 0x4002, 0, 20, MODEM, 83, 7, 1, 0x4002, 0, 0};
    for (unsigned i = 0; i < 13; ++i)
        assert(get_unaligned_le32(tx + 4 * i) == ack[i]);
    assert(ipcr_receive(&s, short_reply, sizeof(short_reply), tx) == 52 && s.responses == 1);
    assert(send_cmd(NETWORK, 0x1236, 79) == 40);
    n = answer(NULL, 0, false);
    rx[37] = 1;
    assert(ipcr_receive(&s, rx, n, tx) == -EMSGSIZE && !s.length);
    n = answer(NULL, REPLY_MAX - 6, false);
    assert(ipcr_receive(&s, rx, n, tx) == -EMSGSIZE && !s.length);
    n = answer(NULL, REPLY_MAX - 7, false);
    assert(!ipcr_receive(&s, rx, n, tx) && s.length == REPLY_MAX);
    puts("PASS reply identity, late and duplicate transactions, payload bounds and ACK");
}

static void flow(void)
{
    reset();
    peers(MODEM);
    for (int i = 1; i <= 10; ++i) {
        assert(send_cmd(NETWORK, i, 36) == 40 && tx[16] == (i == 5));
        ipcr_clear(&s);
    }
    assert(send_cmd(NETWORK, 11, 36) == -EDQUOT);
    u32 n = frame(7, MODEM, 83, 0x4002, false, 20);
    const u32 other[] = {7, MODEM, 82, 0, 0};
    words(rx + 32, other, 5);
    assert(!ipcr_receive(&s, rx, n, tx) && s.pending[NAS] == 10);
    rx[40] = 83;
    assert(!ipcr_receive(&s, rx, n, tx) && !s.pending[NAS]);
    for (int i = 11; i <= 24; ++i) {
        assert(send_cmd(i <= 18 ? NETWORK : MODE, i, i <= 18 ? 32 : 45) == 40);
        ipcr_clear(&s);
    }
    assert(send_cmd(CARD, 25, 47) == -EDQUOT);
    puts("PASS per-service flow control and total query limit");
}

/* Use the production MHI and sysfs callbacks. The mock models ownership
 * and explicit callback order, not real DMA timing or concurrent CPUs. */
struct device { const char *name; };
struct device_driver { int unused; };
struct mhi_device_id { int unused; };
struct mhi_controller { const char *name; struct device *cntrl_dev; };
struct mhi_device {
    struct device dev;
    struct mhi_controller *mhi_cntrl;
    const char *name;
    unsigned ul_chan_id, dl_chan_id;
};
struct mhi_result { int transaction_status; size_t bytes_xferd; void *buf_addr; };
enum { DMA_FROM_DEVICE, DMA_TO_DEVICE, MHI_EOT, GFP_KERNEL, GFP_ATOMIC, CAP_SYS_ADMIN };
typedef int atomic_t;
#define ATOMIC_INIT(n) (n)
#define atomic_read(p) (*(p))
#define DEFINE_SPINLOCK(name) bool name
#define spin_lock_irqsave(lock, flags) do { assert(!*(lock)); *(lock) = true; (flags) = 1; } while (0)
#define spin_unlock_irqrestore(lock, flags) do { assert(*(lock) && (flags)); *(lock) = false; } while (0)
#define PAGE_SIZE 4096
#define BUILD_BUG_ON(x) _Static_assert(!(x), "reply must fit")
#define BIT(x) (1U << (x))
#define sysfs_emit(buf, ...) snprintf(buf, PAGE_SIZE, __VA_ARGS__)
#define dev_name(p) ((p)->name)
#define capable(cap) (privileged)

static struct device pci;
static struct mhi_controller ctrl;
static struct mhi_device channel;
static bool privileged, busy, locked, unbind;
static int refs, depth, allocations, queued, sent, fail_rx, fail_ul, fail_alloc, prepare;
static u8 *uplink, *downlink;
static char page[PAGE_SIZE];
static size_t ul_size;
static void radio_remove(struct mhi_device *mdev);

static int atomic_cmpxchg(int *a, int expected, int desired)
{
    int was = *a;
    if (was == expected)
        *a = desired;
    return was;
}

static struct device *get_device(struct device *d)
{
    assert(d == &channel.dev && !refs);
    ++refs;
    return d;
}

static void put_device(struct device *d)
{
    assert(d == &channel.dev && refs == 1 && !locked);
    --refs;
}

static bool device_trylock(struct device *d)
{
    assert(refs == 1 && !locked);
    if (unbind)
        radio_remove(&channel);
    locked = !busy;
    return locked;
}

static void device_unlock(struct device *d)
{
    assert(refs == 1 && locked);
    locked = false;
}

static int hex2bin(u8 *out, const char *in, size_t n)
{
    const char digits[] = "0123456789abcdef";
    for (size_t i = 0; i < n; ++i) {
        const char *hi = strchr(digits, in[2 * i]), *lo = strchr(digits, in[2 * i + 1]);
        if (!hi || !lo)
            return -EINVAL;
        out[i] = (hi - digits) * 16 + (lo - digits);
    }
    return 0;
}

static void bin2hex(char *out, const u8 *in, size_t n)
{
    const char digits[] = "0123456789abcdef";
    for (size_t i = 0; i < n; ++i) {
        out[2 * i] = digits[in[i] >> 4];
        out[2 * i + 1] = digits[in[i] & 15];
    }
}

static int mhi_prepare_for_transfer(struct mhi_device *mdev) { return prepare; }
static int mhi_get_free_desc_count(struct mhi_device *mdev, int dir)
{
    assert(dir == DMA_FROM_DEVICE);
    return depth;
}

static void *devm_kzalloc(struct device *d, size_t n, int flags);
static int mhi_queue_buf(struct mhi_device *m, int dir, void *buf, size_t n, int flags);
static void *kmemdup(const void *data, size_t n, int flags);
static void kfree(void *p);

#include "callbacks.inc"

static u8 pool[RADIO_DEPTH][RADIO_RX];

static void *devm_kzalloc(struct device *d, size_t n, int flags)
{
    assert(d == &channel.dev && n == RADIO_RX && flags == GFP_KERNEL && !radio_lock);
    assert(allocations < depth && !queued);
    if (++allocations == fail_alloc)
        return NULL;
    return memset(pool[allocations - 1], 0, n);
}

static void *kmemdup(const void *data, size_t n, int flags)
{
    assert(!uplink && radio_lock && n <= TX_MAX && flags == GFP_ATOMIC);
    if (fail_alloc == -1)
        return NULL;
    uplink = malloc(n);
    assert(uplink);
    return memcpy(uplink, data, n);
}

static void kfree(void *p)
{
    assert(uplink && p == uplink);
    free(p);
    uplink = NULL;
}

static int mhi_queue_buf(struct mhi_device *m, int dir, void *buf, size_t n, int flags)
{
    assert(radio_lock && handset == &channel && m == handset && flags == MHI_EOT);
    assert(!fault && allocations == depth);
    if (dir == DMA_TO_DEVICE) {
        assert(buf == uplink && n <= TX_MAX && queued >= depth);
        if (fail_ul)
            return -EAGAIN;
        ++sent;
        ul_size = n;
    } else {
        assert(dir == DMA_FROM_DEVICE && n == RADIO_RX);
        assert(!memcmp(buf, (u8[RADIO_RX]){}, n));
        if (queued < depth)
            assert(buf == pool[queued]);
        else
            assert(buf == downlink);
        if (queued + 1 == fail_rx)
            return -EIO;
        ++queued;
    }
    return 0;
}

static void complete_tx(int status)
{
    assert(uplink);
    struct mhi_result r = {status, status ? 0 : ul_size, uplink};
    radio_ul(&channel, &r);
    assert(!uplink);
}

static void deliver(int status, u32 length)
{
    downlink = pool[0];
    if (!status && length <= RADIO_RX)
        memcpy(downlink, rx, length);
    struct mhi_result r = {status, length, downlink};
    radio_dl(&channel, &r);
}

static void fresh_device(void)
{
    assert(!refs && !locked && !radio_lock && !uplink);
    pci.name = "0002:01:00.0";
    ctrl = (struct mhi_controller){"qcom-sdx55m-alioth", &pci};
    channel = (struct mhi_device){{0}, &ctrl, "X55_IPCR", 20, 21};
    radio_state = (struct ipcr_session){};
    handset = NULL;
    privileged = true;
    busy = unbind = live = false;
    fault = claimed = prepare = fail_rx = fail_ul = fail_alloc = 0;
    sent = queued = allocations = 0;
    depth = RADIO_DEPTH;
    assert(link_status_show(NULL, page) == 5 && !strcmp(page, "idle\n"));
}

static void probe_cases(void)
{
    fresh_device();
    pci.name = "0000:01:00.0";
    assert(radio_probe(&channel, NULL) == -ENODEV && !claimed);
    pci.name = "0002:01:00.0";
    channel.name = "IPCR";
    assert(radio_probe(&channel, NULL) == -ENODEV && !claimed);
    channel.name = "X55_IPCR";
    channel.dl_chan_id = 23;
    assert(radio_probe(&channel, NULL) == -ENODEV && !claimed);
    channel.dl_chan_id = 21;
    channel.ul_chan_id = 22;
    assert(radio_probe(&channel, NULL) == -ENODEV && !claimed);
    channel.ul_chan_id = 20;
    ctrl.name = "other";
    assert(radio_probe(&channel, NULL) == -ENODEV && !claimed);
    const int errors[] = {-EIO, -ERANGE, -ERANGE, -ENOMEM, -EIO, -ENOMEM, -EAGAIN};
    for (unsigned test = 0; test < sizeof(errors) / sizeof(*errors); ++test) {
        fresh_device();
        switch (test) {
        case 0: prepare = -EIO; break;
        case 1: depth = 0; break;
        case 2: depth++; break;
        case 3: fail_alloc = 2; break;
        case 4: fail_rx = 2; break;
        case 5: fail_alloc = -1; break;
        case 6: fail_ul = 1; break;
        }
        assert(radio_probe(&channel, NULL) == errors[test]);
        assert(fault == errors[test] && !handset && !live && !sent);
        assert(radio_probe(&channel, NULL) == -ENODEV && !uplink);
    }
    puts("PASS MHI binding, one probe, queue setup, initial failures and ownership");
}

static void start_link(void)
{
    fresh_device();
    assert(radio_probe(&channel, NULL) == 0 && live && claimed && !fault);
    assert(allocations == depth && queued == depth && sent == 1 && ul_size == 52);
    memcpy(tx, uplink, ul_size);
    expect_hello(QRTR_NODE_BCAST);
    complete_tx(0);
    assert(radio_probe(&channel, NULL) == -ENODEV && live && !fault);
    u32 n = frame(2, ROUTER, QRTR_PORT_CTRL, QRTR_PORT_CTRL, false, 4);
    rx[32] = 2;
    deliver(0, n);
    assert(sent == 2 && ul_size == 52);
    memcpy(tx, uplink, ul_size);
    expect_hello(ROUTER);
    complete_tx(0);
    const u8 ids[] = {CARD, MODE, NETWORK};
    for (u32 i = 0; i < sizeof(ids); ++i) {
        n = frame(4, ROUTER, QRTR_PORT_CTRL, QRTR_PORT_CTRL, false, 20);
        words(rx + 32, (u32[]){4, ids[i], 1, MODEM, 81 + i}, 5);
        deliver(0, n);
    }
    assert(queued == depth + 4 && sent == 2 && !uplink);
    assert(link_status_show(NULL, page) > 0);
    assert(!strcmp(page, "hello=1 announcements=3 services=7 target=1 sent=0 answers=0 ignored=0\n"));
}

#define store(cmd) query_store(NULL, cmd, sizeof(cmd) - 1)
#define ASK_CARD "0b0001002f000000\n"
static void access_cases(void)
{
    start_link();
    privileged = false;
    assert(store(ASK_CARD) == -EPERM && query_show(NULL, page) == -EPERM);
    privileged = true;
    assert(store("drop") == -EINVAL && store("0b0001002f00000g\n") == -EINVAL);
    assert(store("0b0001002f000000 ") == -EINVAL && store("0300010021000000\n") == -EPERM);
    busy = true;
    assert(store(ASK_CARD) == -EBUSY && !refs && sent == 2);
    busy = false;
    assert(store(ASK_CARD) == 17 && ul_size == 40 && sent == 3);
    assert(query_show(NULL, page) == -EAGAIN && store("020002002d000000\n") == -EBUSY);
    complete_tx(0);
    s = radio_state;
    u32 n = answer(empty, sizeof(empty), true);
    deliver(0, n);
    assert(ul_size == 52 && sent == 4 && radio_state.empty);
    complete_tx(0);
    assert(query_show(NULL, page) == 77 && page[76] == '\n');
    assert(!memcmp(page, "0201002f001f00", 14));
    assert(store("drop\n") == 5 && query_show(NULL, page) == -EAGAIN);
    assert(store("020002002d000000\n") == 17);
    complete_tx(0);
    n = frame(5, ROUTER, QRTR_PORT_CTRL, QRTR_PORT_CTRL, false, 20);
    words(rx + 32, (u32[]){5, MODE, 1, MODEM, 82}, 5);
    deliver(0, n);
    assert(fault == -ESTALE && query_show(NULL, page) == -ENODEV && store("drop\n") == -ENODEV);
    assert(link_status_show(NULL, page) > 0 && !strncmp(page, "failed ", 7));
    deliver(-ENOTCONN, 0);
    radio_remove(&channel);
    assert(fault == -ESTALE && !handset && !live && !radio_state.requests);
    puts("PASS sysfs access, service traffic, withdrawal and reset during a request");
}

static void link_failures(void)
{
    for (int test = 0; test < 7; ++test) {
        start_link();
        int before = queued;
        switch (test) {
        case 0: fail_ul = 1; assert(store(ASK_CARD) == -EAGAIN && !uplink); break;
        case 1: assert(store(ASK_CARD) == 17); complete_tx(-ENOTCONN); break;
        case 2: deliver(-EOVERFLOW, RADIO_RX); break;
        case 3: deliver(0, RADIO_RX + 1); break;
        case 4: deliver(-ENOTCONN, 0); break;
        case 5: fail_rx = queued + 1; deliver(0, 52); break;
        case 6: unbind = true; assert(store(ASK_CARD) == -ENODEV && !refs); break;
        }
        int err = fault;
        assert(err < 0 && store(ASK_CARD) == -ENODEV && query_show(NULL, page) == -ENODEV);
        deliver(0, 52);
        assert(queued == before && !uplink);
        if (live)
            radio_remove(&channel);
        assert(!live && !handset && fault == err && !refs && !locked && !radio_lock);
    }
    puts("PASS MHI submit, completion, overflow, disconnect and removal interleavings");
}

int main(void)
{
    handshake();
    routes();
    policy();
    gates();
    validity();
    matching();
    flow();
    probe_cases();
    access_cases();
    link_failures();
    return 0;
}
