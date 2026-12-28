// SPDX-License-Identifier: GPL-2.0-only
/* Real candidate callbacks, synthetic peer, no device or file access. */
#include "fixture.inc"

static void *kmalloc(size_t n, int flags);
static void *kzalloc(size_t n, int flags);
#include "callbacks.inc"

enum { REMOTE = 42, PORT = 72 };
static const u8 rrq[] = "\0\1/readonly/firmware/image/modem_pr/so/demo.mbn\0octet";
static const u8 wrq[] = "\0\2/readonly/firmware/image/modem_pr/so/demo.mbn\0octet";
static const u8 ack[] = {0, 4, 0, 1};
static const u8 data[] = {0, 3, 0, 1, 0xab, 0xcd, 0xef};
static const u8 oack[] = "\0\6blksize\0" "512";
static const u8 denied[] = "\0\5\0\2refused";
static u8 pool[3][RADIO_RX];
static char page[PAGE_SIZE];
static int released, heap;
static struct pending { u8 *bytes; size_t len; } dma[4];

static void zeroed(const void *buf, size_t n)
{
    const u8 *p = buf;
    for (size_t i = 0; i < n; ++i)
        assert(!p[i]);
}

static void *devm_kzalloc(struct device *d, size_t n, int flags)
{
    assert(d == &channel.dev && n == RADIO_RX && flags == GFP_KERNEL && !radio_lock);
    assert(allocations < depth);
    return memset(pool[allocations++], 0, n);
}

static void *kmalloc(size_t n, int flags)
{
    assert((flags == GFP_ATOMIC && radio_lock) || (flags == GFP_KERNEL && !radio_lock));
    if (fail_alloc && --fail_alloc == 0)
        return NULL;
    ++heap;
    void *p = malloc(n);
    assert(p);
    return p;
}

static void *kzalloc(size_t n, int flags)
{
    void *p = kmalloc(n, flags);
    return p ? memset(p, 0, n) : p;
}

static void *kmemdup(const void *data, size_t n, int flags)
{
    void *p = kmalloc(n, flags);
    return p ? memcpy(p, data, n) : p;
}

static void kfree(void *p)
{
    assert(p && heap > 0);
    --heap;
    free(p);
}

static int mhi_queue_buf(struct mhi_device *m, int dir, void *buf, size_t n, int flags)
{
    assert(m == handset && m == &channel && radio_lock && !fault && flags == MHI_EOT);
    if (dir == DMA_FROM_DEVICE) {
        assert(n == RADIO_RX && buf == pool[queued < depth ? queued : 0]);
        zeroed(buf, n);
        if (fail_rx)
            return -EIO;
        ++queued;
        return 0;
    }
    assert(dir == DMA_TO_DEVICE && queued >= depth && n >= 32 && n <= 32 + PR_TX);
    if (fail_ul)
        return fail_ul;
    assert(sent - released < 4);
    dma[sent++ % 4] = (struct pending){buf, n};
    return 0;
}

static void complete(int status)
{
    assert(released < sent);
    struct pending p = dma[released++ % 4];
    struct mhi_result item = {status, status ? 0 : p.len, p.bytes};
    radio_ul(&channel, &item);
}

/* Compare every field, including padding, without the driver's decoder. */
static void expect_tx(u32 kind, u32 from, u32 node, u32 port, bool confirm,
                      const u8 *body, u32 n)
{
    assert(released < sent);
    struct pending p = dma[released % 4];
    const u32 header[] = {1, kind, 1, from, confirm, n, node, port};
    assert(p.len == 32 + ALIGN(n, 4));
    for (int i = 0; i < 8; ++i)
        assert(get_unaligned_le32(p.bytes + i * 4) == header[i]);
    assert(!memcmp(p.bytes + 32, body, n));
    zeroed(p.bytes + 32 + n, ALIGN(n, 4) - n);
    complete(0);
}

static void control(u32 kind, u32 from, u32 node, u32 port, u32 a, u32 b, u32 c, u32 d)
{
    const u32 fields[] = {kind, a, b, c, d};
    u8 body[20];
    for (int i = 0; i < 5; ++i)
        put_unaligned_le32(fields[i], body + i * 4);
    expect_tx(kind, from, node, port, false, body, sizeof(body));
}

static void receive(u32 kind, u32 node, u32 port, u32 to, u32 dest, bool confirm,
                    const u8 *body, u32 n)
{
    assert(!radio_lock && !fault && n && n <= RADIO_RX - 32);
    int old = queued;
    const u32 header[] = {1, kind, node, port, confirm, n, to, dest};
    for (int i = 0; i < 8; ++i)
        put_unaligned_le32(header[i], pool[0] + 4 * i);
    memcpy(pool[0] + 32, body, n);
    struct mhi_result item = {0, 32 + ALIGN(n, 4), pool[0]};
    radio_dl(&channel, &item);
    assert(queued == old + !fault);
    zeroed(pool[0], RADIO_RX);
}

static void hello(void)
{
    const u8 greeting[20] = {2};
    receive(2, REMOTE, QRTR_PORT_CTRL, 1, QRTR_PORT_CTRL, false, greeting, 20);
}

static void notice(void)
{
    control(4, QRTR_PORT_CTRL, REMOTE, QRTR_PORT_CTRL, 4096, 0x301, 1, 0x5000);
}

static void start(bool advertise)
{
    if (live)
        radio_remove(&channel);
    assert(!refs && !locked && !radio_lock && !heap && sent == released);
    zeroed(&files, sizeof(files));
    pci.name = "0002:01:00.0";
    ctrl = (struct mhi_controller){"qcom-sdx55m-alioth", &pci};
    channel = (struct mhi_device){{0}, &ctrl, "X55_IPCR", 20, 21};
    privileged = true;
    busy = unbind = false;
    fault = claimed = prepare = fail_rx = fail_ul = fail_alloc = 0;
    sent = released = queued = allocations = 0;
    depth = 3;
    assert(configuration_show(NULL, page) == -EAGAIN);
    assert(link_status_show(NULL, page) == 5);
    assert(!radio_probe(&channel, NULL) && live && claimed && queued == depth);
    control(2, QRTR_PORT_CTRL, QRTR_NODE_BCAST, QRTR_PORT_CTRL, 0, 0, 0, 0);
    assert(query_show(NULL, page) == -EAGAIN && query_store(NULL, "drop\n", 5) == 5);
    if (advertise) {
        hello();
        assert(sent - released == 2);
        control(2, QRTR_PORT_CTRL, REMOTE, QRTR_PORT_CTRL, 0, 0, 0, 0);
        notice();
    }
}

static void take(u8 id, const u8 *body, u32 n)
{
    const u32 head = files.head;
    u8 result[PR_RX + 1];
    ssize_t len = configuration_show(NULL, page);
    assert(len == 2 * (n + 1) + 1 && page[len - 1] == '\n' && n <= PR_RX);
    assert(!hex2bin(result, page, n + 1));
    assert(result[0] == id && !memcmp(result + 1, body, n));
    for (u32 i = head; i < files.head; ++i)
        zeroed(&files.queue[i % PR_QUEUE], sizeof(files.queue[0]));
}

static int submit(u8 id, u8 action, u16 offset, const u8 *body, u32 n)
{
    const u8 hdr[] = {id, action, offset, offset >> 8};
    assert(n <= PR_PIECE + 1);
    bin2hex(page, hdr, 4);
    if (n)
        bin2hex(page + 8, body, n);
    page[8 + 2 * n] = '\n';
    ssize_t rc = configuration_store(NULL, page, 9 + 2 * n);
    assert(!locked && !refs && !radio_lock);
    assert(rc < 0 || rc == 9 + 2 * n);
    return rc < 0 ? (int)rc : 0;
}

static u32 request(u8 id, u32 port)
{
    receive(1, REMOTE, port, 1, PR_PORT, false, rrq, sizeof(rrq));
    take(id, rrq, sizeof(rrq));
    return files.peers[id - 1].local;
}

static void bootstrap(void)
{
    start(false);
    receive(1, REMOTE, PORT, 1, PR_PORT, true, rrq, sizeof(rrq));
    assert(!files.serial && sent == released && configuration_show(NULL, page) == -EAGAIN);
    for (int i = 0; i < 7; ++i) {
        hello();
        if (!i)
            control(2, QRTR_PORT_CTRL, REMOTE, QRTR_PORT_CTRL, 0, 0, 0, 0);
        if (i < 4)
            notice();
        assert(sent == released);
    }
    assert(files.notices == 4 && !radio_state.requests);
    puts("PASS hello, service 4096 instance 3 version 1 and bounded advertisements");
}

static void access_and_ack(void)
{
    start(true);
    receive(1, REMOTE, PORT, 1, PR_PORT, true, rrq, sizeof(rrq));
    control(7, PR_PORT, REMOTE, PORT, 1, PR_PORT, 0, 0);
    privileged = false;
    assert(configuration_show(NULL, page) == -EPERM && !files.head);
    assert(submit(1, 2, 0, data, sizeof(data)) == -EPERM && !files.packets);
    privileged = true;
    take(1, rrq, sizeof(rrq));
    assert(configuration_show(NULL, page) == -EAGAIN);
    assert(!submit(1, 2, 0, oack, sizeof(oack)));
    expect_tx(1, PR_PORT + 1, REMOTE, PORT, false, oack, sizeof(oack));
    receive(1, REMOTE, PORT, 1, PR_PORT + 1, true, ack, sizeof(ack));
    control(7, PR_PORT + 1, REMOTE, PORT, 1, PR_PORT + 1, 0, 0);
    take(1, ack, sizeof(ack));
    assert(configuration_show(NULL, page) == -EAGAIN);
    puts("PASS root-only sysfs, one-shot queue reads and QRTR acknowledgements");
}

static void peers(void)
{
    start(true);
    u32 a = request(1, PORT), b = request(2, PORT + 1);
    assert(a != b && request(1, PORT) == a && files.serial == 2);
    receive(1, REMOTE + 1, PORT, 1, a, true, ack, sizeof(ack));
    receive(1, REMOTE, PORT + 1, 1, a, true, ack, sizeof(ack));
    receive(1, REMOTE, PORT, 1, b, true, ack, sizeof(ack));
    assert(configuration_show(NULL, page) == -EAGAIN && sent == released);
    receive(1, REMOTE, PORT, 1, a, false, ack, sizeof(ack));
    assert(!submit(1, 0, 0, NULL, 0));
    /* Port a still has a queued ACK when slot 1 is reused. */
    u32 c = request(1, PORT);
    assert(a != c && b != c);
    receive(1, REMOTE, PORT, 1, a, false, ack, sizeof(ack));
    receive(1, REMOTE, PORT + 1, 1, b, false, ack, sizeof(ack));
    take(2, ack, sizeof(ack));
    assert(configuration_show(NULL, page) == -EAGAIN);
    assert(!submit(2, 2, 0, data, sizeof(data)));
    assert(!submit(1, 2, 0, data, sizeof(data)));
    expect_tx(1, b, REMOTE, PORT + 1, false, data, sizeof(data));
    expect_tx(1, c, REMOTE, PORT, false, data, sizeof(data));
    assert(!submit(2, 0, 0, NULL, 0));
    assert(submit(2, 2, 0, data, sizeof(data)) == -ESTALE);
    assert(fault == -ESTALE && sent == released && configuration_show(NULL, page) == -ENODEV);
    puts("PASS independent peers, delayed ACKs, released tokens and port replacement");
}

static void refusals(void)
{
    start(true);
    receive(1, REMOTE, PORT, 1, PR_PORT, false, wrq, sizeof(wrq));
    take(1, wrq, sizeof(wrq));
    assert(files.peers[0].denied && !submit(1, 2, 0, denied, sizeof(denied)));
    expect_tx(1, PR_PORT + 1, REMOTE, PORT, false, denied, sizeof(denied));
    assert(submit(1, 2, 0, data, sizeof(data)) == -EPERM && sent == released);
    for (int test = 0; test < 6; ++test) {
        start(true);
        request(1, PORT);
        switch (test) {
        case 0: assert(submit(1, 2, 0, wrq, sizeof(wrq)) == -EPERM); break;
        case 1: assert(submit(1, 2, 0, ack, sizeof(ack)) == -EPERM); break;
        case 2: assert(submit(0, 2, 0, data, sizeof(data)) == -EINVAL); break;
        case 3: assert(submit(PORT, 2, 0, data, sizeof(data)) == -EINVAL); break;
        case 4: assert(submit(1, 3, 0, data, sizeof(data)) == -EINVAL); break;
        case 5: assert(submit(1, 2, 0, (u8[32]){1, 0, 0, 0, 1}, 32) == -EPERM); break;
        }
        assert(fault && !files.packets && sent == released);
    }
    puts("PASS write refusal, invalid opcodes and no caller-supplied destination");
}

static void fragments(void)
{
    start(true);
    u32 local = request(1, PORT);
    u8 full[8196] = {0, 3, 0, 1};
    for (unsigned i = 4; i < sizeof(full); ++i)
        full[i] = (i * 19) ^ (i >> 8);
    for (int off = 0; off < 8000; off += 2000) {
        assert(!submit(1, 1, off, full + off, 2000));
        assert(!files.packets && sent == released && files.buffered == (u32)off + 2000);
    }
    assert(!submit(1, 2, 8000, full + 8000, 196));
    expect_tx(1, local, REMOTE, PORT, false, full, sizeof(full));
    assert(!files.buffered && !files.token && files.total == 8196 && files.packets == 1);
    zeroed(files.block, sizeof(files.block));
    for (int test = 0; test < 6; ++test) {
        start(true);
        request(1, PORT);
        request(2, PORT + 1);
        assert(!submit(1, 1, 0, full, 2000));
        switch (test) {
        case 0: assert(submit(1, 2, 2001, data, 4) == -EINVAL); break;
        case 1: assert(submit(1, 2, 1999, data, 4) == -EINVAL); break;
        case 2: assert(submit(1, 1, 0, data, 4) == -EINVAL); break;
        case 3: assert(submit(2, 2, 2000, data, 4) == -EINVAL); break;
        case 4: assert(submit(1, 0, 0, NULL, 0) == -EINVAL); break;
        case 5:
            for (int i = 1; i < 4; ++i)
                assert(!submit(1, 1, i * 2000, full, 2000));
            assert(submit(1, 2, 8000, full, 197) == -EINVAL);
            break;
        }
        assert(fault && !files.packets && sent == released);
    }
    puts("PASS fragmented 8196-byte datagram, lost and reordered fragments");
}

static void flow(void)
{
    start(true);
    u32 local = request(1, PORT);
    u32 other = request(2, PORT + 1);
    for (int i = 1; i <= 10; ++i) {
        assert(!submit(1, 2, 0, data, sizeof(data)));
        expect_tx(1, local, REMOTE, PORT, i == 5, data, sizeof(data));
    }
    assert(!submit(2, 2, 0, data, sizeof(data)));
    expect_tx(1, other, REMOTE, PORT + 1, false, data, sizeof(data));
    assert(!submit(1, 1, 0, data, 4));
    assert(submit(1, 2, 4, data + 4, 3) == -EAGAIN);
    assert(files.buffered == 4 && !fault && files.packets == 11 && sent == released);
    u8 resume[20] = {7, 0, 0, 0, REMOTE, 0, 0, 0, PORT};
    for (int wrong = 0; wrong < 6; ++wrong) {
        resume[4] = REMOTE + (wrong == 4);
        resume[8] = PORT + (wrong == 5);
        receive(7, REMOTE + (wrong == 0), PORT + (wrong == 1), 1 + (wrong == 2),
                local + (wrong == 3), false, resume, sizeof(resume));
        assert(files.peers[0].unconfirmed == 10);
    }
    resume[8] = PORT;
    receive(7, REMOTE, PORT, 1, local, false, resume, sizeof(resume));
    assert(!files.peers[0].unconfirmed);
    assert(files.peers[1].unconfirmed == 1);
    assert(!submit(1, 2, 4, data + 4, 3));
    expect_tx(1, local, REMOTE, PORT, false, data, sizeof(data));
    fail_ul = -EAGAIN;
    assert(submit(1, 2, 0, data, sizeof(data)) == -EAGAIN && !fault && !heap);
    fail_ul = 0;
    assert(!submit(1, 2, 0, data, sizeof(data)));
    expect_tx(1, local, REMOTE, PORT, false, data, sizeof(data));
    assert(files.packets == 13 && files.total == 13 * sizeof(data));
    puts("PASS per-peer backpressure, resume identity, retries and transmit completion");
}

static void quotas(void)
{
    start(true);
    for (int i = 0; i < 8; ++i)
        request(i + 1, PORT + i);
    receive(1, REMOTE, PORT + 8, 1, PR_PORT, false, rrq, sizeof(rrq));
    assert(fault == -ENOSPC && files.serial == 8);
    start(true);
    for (int loop = 0; loop < 3; ++loop) {
        for (int i = 0; i < 64; ++i)
            receive(1, REMOTE, PORT, 1, PR_PORT, false, rrq, sizeof(rrq));
        if (loop != 2)
            for (int i = 0; i < 64; ++i)
                take(1, rrq, sizeof(rrq));
    }
    receive(1, REMOTE, PORT, 1, PR_PORT, false, rrq, sizeof(rrq));
    assert(fault == -ENOSPC && files.tail - files.head == 64);
    start(true);
    files.serial = 8191;
    assert(request(1, PORT) == PR_PORT + 8192);
    assert(!submit(1, 0, 0, NULL, 0));
    receive(1, REMOTE, PORT, 1, PR_PORT, false, rrq, sizeof(rrq));
    assert(fault == -ENOSPC);
    for (int bytes = 0; bytes <= 1; ++bytes) {
        start(true);
        u32 local = request(1, PORT);
        if (bytes)
            files.total = (128U << 20) - sizeof(data);
        else
            files.packets = 99999;
        assert(!submit(1, 2, 0, data, sizeof(data)));
        expect_tx(1, local, REMOTE, PORT, false, data, sizeof(data));
        assert(submit(1, 2, 0, data, sizeof(data)) == -EDQUOT);
        assert(fault == -EDQUOT && sent == released);
    }
    puts("PASS peer, queue, port, packet and byte budgets");
}

static void failures(void)
{
    start(true);
    receive(1, REMOTE, PORT, 2, PR_PORT, false, rrq, sizeof(rrq));
    receive(1, 1, PORT, 1, PR_PORT, false, rrq, sizeof(rrq));
    receive(1, REMOTE, QRTR_PORT_CTRL, 1, PR_PORT, false, rrq, sizeof(rrq));
    receive(1, REMOTE, PORT, 1, PR_PORT, false, ack, sizeof(ack));
    receive(1, REMOTE, PORT, 1, PR_PORT, false, (u8[1025]){0, 1}, 1025);
    assert(!files.serial && configuration_show(NULL, page) == -EAGAIN);
    assert(configuration_store(NULL, "z1010000\n", 9) == -EINVAL);
    assert(configuration_store(NULL, "01010000.", 9) == -EINVAL);
    assert(submit(1, 1, 0, (u8[2001]){}, 2001) == -EINVAL);
    request(1, PORT);
    busy = true;
    assert(submit(1, 2, 0, data, sizeof(data)) == -EBUSY && !heap);
    busy = false;
    fail_alloc = 1;
    assert(submit(1, 2, 0, data, sizeof(data)) == -ENOMEM && !fault && !heap);
    fail_alloc = 2;
    assert(submit(1, 2, 0, data, sizeof(data)) == -ENOMEM && fault == -ENOMEM && !heap);
    start(true);
    request(1, PORT);
    unbind = true;
    assert(submit(1, 2, 0, data, sizeof(data)) == -ENODEV && !heap && !live);
    zeroed(&files, sizeof(files));
    start(true);
    request(1, PORT);
    assert(!submit(1, 2, 0, data, sizeof(data)));
    assert(heap == 1 && !refs);
    complete(-ENOTCONN);
    assert(!heap && fault == -ENOTCONN);
    radio_remove(&channel);
    zeroed(&files, sizeof(files));
    assert(!refs && !locked && !live && !radio_lock && sent == released);
    puts("PASS invalid input, unavailable memory, device withdrawal and reset");
}

int main(void)
{
    bootstrap();
    access_and_ack();
    peers();
    refusals();
    fragments();
    flow();
    quotas();
    failures();
    return 0;
}
