// SPDX-License-Identifier: GPL-2.0-only
/* Replay the actual patched MHI callbacks. Neither end has a network device. */
#define RAM_TRIAL
#define kfree_sensitive kfree
#include "test-pr-handoff.c"

static const u8 set_cfg[] = "\0\2/readwrite/mcfg.tmp\0octet";
static const u8 get_cfg[] = "\0\1/readwrite/mcfg.tmp\0octet";
static const u8 set_check[] = "\0\2/readwrite/server_check.txt\0octet";
static const u8 get_check[] = "\0\1/readwrite/server_check.txt\0octet";

static void stats(const char *line)
{
    privileged = false;
    assert(file_stats_show(NULL, page) == -EPERM);
    privileged = true;
    assert(file_stats_show(NULL, page) == (int)strlen(line) && !strcmp(page, line));
    assert(!radio_lock && !fault && !radio_state.requests && !radio_state.responses);
}

static void transfer(const u8 *wr, u32 wlen, const u8 *rd, u32 rlen)
{
    start(true);
    const u32 a = PR_PORT + 1, b = PR_PORT + 2;
    const u8 zero[] = {0, 4, 0, 0};
    receive(1, REMOTE, PORT, 1, PR_PORT, false, wr, wlen);
    take(1, wr, wlen);
    assert(files.peers[0].writing && !files.peers[0].denied);
    assert(!submit(1, 2, 0, zero, sizeof(zero)));
    expect_tx(1, a, REMOTE, PORT, false, zero, sizeof(zero));
    /* Retransmitting the original WRQ uses the same token up to first DATA. */
    receive(1, REMOTE, PORT, 1, PR_PORT, false, wr, wlen);
    take(1, wr, wlen);
    assert(files.serial == 1);
    receive(1, REMOTE, PORT, 1, a, true, data, sizeof(data));
    control(7, a, REMOTE, PORT, 1, a, 0, 0);
    take(1, data, sizeof(data));
    assert(!submit(1, 2, 0, ack, sizeof(ack)));
    expect_tx(1, a, REMOTE, PORT, false, ack, sizeof(ack));
    receive(1, REMOTE, PORT, 1, PR_PORT, false, rd, rlen);
    assert(!submit(1, 0, 0, NULL, 0));
    zeroed(&files.peers[0], sizeof(files.peers[0]));
    take(2, rd, rlen);
    assert(files.peers[1].local == b && !files.peers[1].writing);
    /* Late DATA sent to the old port cannot become a request on the new one. */
    receive(1, REMOTE, PORT, 1, a, false, data, sizeof(data));
    receive(1, REMOTE, PORT, 1, b, false, data, sizeof(data));
    assert(configuration_show(NULL, page) == -EAGAIN);
    assert(!submit(2, 2, 0, data, sizeof(data)));
    expect_tx(1, b, REMOTE, PORT, false, data, sizeof(data));
    receive(1, REMOTE, PORT, 1, b, false, ack, sizeof(ack));
    /* Even a repeated RRQ can start a new transfer after the final ACK. */
    receive(1, REMOTE, PORT, 1, PR_PORT, false, rd, rlen);
    take(2, ack, sizeof(ack));
    assert(!submit(2, 0, 0, NULL, 0));
    take(1, rd, rlen);
    assert(files.peers[0].local == b + 1);
    assert(!submit(1, 0, 0, NULL, 0));
    assert(files.rrq.delivered == 2 && files.wrq.delivered == 2);
    assert(!files.rrq.stale && !files.wrq.stale && files.head == files.tail);
    if (wr == set_cfg)
        stats("2 2 2 0 2 0 2 2 2 0 2 0 0 4 4\n");
    else
        stats("2 2 2 0 0 2 2 2 2 0 0 2 0 4 4\n");
}

static void owners_and_counts(void)
{
    start(false);
    receive(1, REMOTE, PORT, 1, PR_PORT, false, rrq, sizeof(rrq));
    stats("1 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n");
    start(true);
    receive(1, REMOTE, PORT, 1, PR_PORT, false, set_cfg, sizeof(set_cfg));
    stats("0 0 0 0 0 0 1 1 0 0 1 0 0 4 4\n");
    take(1, set_cfg, sizeof(set_cfg));
    assert(!submit(1, 0, 0, NULL, 0));
    receive(1, REMOTE+1, PORT, 1, PR_PORT, false, set_cfg, sizeof(set_cfg));
    receive(1, REMOTE+1, PORT, 1, PR_PORT, false, get_cfg, sizeof(get_cfg));
    assert(configuration_show(NULL, page) == -EAGAIN && sent == released);
    stats("1 0 0 0 1 0 2 1 1 0 2 0 2 4 3\n");
    receive(1, REMOTE, PORT, 1, PR_PORT, false, get_cfg, sizeof(get_cfg));
    assert(!submit(1, 0, 0, NULL, 0));
    assert(configuration_show(NULL, page) == -EAGAIN);
    stats("2 1 0 1 2 0 2 1 1 0 2 0 2 4 3\n");
    for (int same = 0; same <= 1; ++same) {
        start(true);
        const u32 target = REMOTE + !same;
        const u32 services[] = {11, 2, 3};
        for (u32 i = 0; i < 3; ++i) {
            u8 payload[20] = {4};
            put_unaligned_le32(services[i], payload + 4);
            put_unaligned_le32(target, payload + 12);
            put_unaligned_le32(120 + i, payload + 16);
            receive(4, REMOTE, QRTR_PORT_CTRL, 1, QRTR_PORT_CTRL, false, payload, sizeof(payload));
        }
        receive(1, target, PORT, 1, PR_PORT, false, get_check, sizeof(get_check));
        take(1, get_check, sizeof(get_check));
        stats(same ? "1 1 1 0 0 1 0 0 0 0 0 0 0 1 1\n" :
                     "1 1 1 0 0 1 0 0 0 0 0 0 0 2 1\n");
    }
    puts("PASS arrivals, queue, handoff, stale, owner checks and source comparison");
}

static void modes(void)
{
    const char *wrong[] = {"/readwrite/mcfg.tmpx", "/readwrite/MCFG.tmp",
        "mcfg.tmp", "/readwrite//server_check.txt", "/readwrite/server_check.txt/",
        "/readwrite/../mcfg.tmp", "/readonly/firmware/image/modem_pr/mcfg.tmp"};
    for (unsigned i = 0; i < sizeof(wrong)/sizeof(*wrong); ++i) {
        u8 buf[128] = {0, 2};
        unsigned size = strlen(wrong[i]) + 3;
        memcpy(buf + 2, wrong[i], size - 2);
        memcpy(buf + size, "octet", 6);
        start(true);
        receive(1, REMOTE, PORT, 1, PR_PORT, false, buf, size + 6);
        take(1, buf, size + 6);
        assert(files.peers[0].denied && !files.peers[0].writing);
        assert(submit(1, 2, 0, ack, sizeof(ack)) == -EPERM && sent == released);
    }
    for (int mode = 0; mode < 3; ++mode) {
        start(true);
        receive(1, REMOTE, PORT, 1, PR_PORT, false, set_check, sizeof(set_check));
        take(1, set_check, sizeof(set_check));
        assert(!submit(1, 2, 0, oack, sizeof(oack)));
        expect_tx(1, PR_PORT + 1, REMOTE, PORT, false, oack, sizeof(oack));
        u8 body[PR_RX + 1] = {0, 3, 0, 1};
        receive(1, REMOTE, PORT, 1, PR_PORT + 1, false, ack, sizeof(ack));
        receive(1, REMOTE, PORT, 1, PR_PORT + 1, false, body, sizeof(body));
        assert(configuration_show(NULL, page) == -EAGAIN);
        receive(1, REMOTE, PORT, 1, PR_PORT + 1, false, body, PR_RX);
        take(1, body, PR_RX);
        if (!mode)
            assert(submit(1, 2, 0, data, sizeof(data)) == -EPERM);
        else if (mode == 1)
            assert(submit(1, 2, 0, (u8[]){0,4,0,1,0}, 5) == -EPERM);
        else {
            assert(!submit(1, 2, 0, denied, sizeof(denied)));
            expect_tx(1, PR_PORT + 1, REMOTE, PORT, false, denied, sizeof(denied));
        }
        assert(sent == released);
    }
    puts("PASS exact names, permitted reply types and 1020-byte incoming blocks");
}

/* The Python harness generates these request/response pairs from the
 * actual service. The peer independently checks every transport frame. */
static void paired(const u8 *body, u32 len, const u8 *out, u32 n, bool release)
{
    const bool initial = body[1] == 1 || body[1] == 2;
    receive(1, REMOTE, PORT, 1, initial ? PR_PORT : files.peers[0].local, false, body, len);
    take(1, body, len);
    if (n) {
        const u32 local = files.peers[0].local;
        const bool confirm = files.peers[0].unconfirmed == 4;
        for (u32 off = 0; off < n; off += PR_PIECE) {
            const bool last = n - off <= PR_PIECE;
            assert(!submit(1, last ? 2 : 1, off, out + off, last ? n - off : PR_PIECE));
        }
        expect_tx(1, local, REMOTE, PORT, confirm, out, n);
    }
    if (release)
        assert(!submit(1, 0, 0, NULL, 0));
    assert(sent == released && !fault && !heap);
}

int main(void)
{
    assert(!pr_transport_suite());
    for (int same = 1; same >= 0; --same)
        for (int after = 0; after <= 1; ++after)
            handoff(same, after);
    transfer(set_cfg, sizeof(set_cfg), get_cfg, sizeof(get_cfg));
    transfer(set_check, sizeof(set_check), get_check, sizeof(get_check));
    puts("PASS both RAM transfers, same-port readback and late packets");
    owners_and_counts();
    modes();
    start(true);
#include "paired.inc"
    assert(files.head == files.tail && !files.peers[0].local);
    puts("PASS byte-exact round trips through the transport and RAM service");
    radio_remove(&channel);
    zeroed(&files, sizeof(files));
    return 0;
}
