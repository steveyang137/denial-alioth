// SPDX-License-Identifier: GPL-2.0-only
/* Existing transport fixtures plus both header formats of RESUME_TX. */
#define kfree_sensitive kfree
#define main original_suite
#include "test-pr-transport.c"
#undef main

static void notify(u32 src, u32 from, u32 to, u32 dst,
                   u32 cmd, u32 client, u32 port, u32 length)
{
    u8 msg[20] = {};
    put_unaligned_le32(cmd, msg);
    put_unaligned_le32(client, msg + 4);
    put_unaligned_le32(port, msg + 8);
    receive(QRTR_TYPE_RESUME_TX, src, from, to, dst, false, msg, length);
    assert(sent == released && !radio_lock && !fault);
}

static void resume_on(u32 from, u32 to)
{
    notify(REMOTE, from, 1, to, 7, REMOTE, PORT, 20);
}

static void statistics(const char *expected)
{
    privileged = false;
    assert(file_stats_show(NULL, page) == -EPERM);
    privileged = true;
    ssize_t len = file_stats_show(NULL, page);
    assert(len > 0 && len < 1024 && len == (ssize_t)strlen(page));
    const char *second = strchr(page, '\n');
    assert(second && !strcmp(second + 1, expected));
    assert(!radio_lock && !radio_state.requests && !radio_state.responses);
}

static void push_blocks(u8 id, u32 local, int count)
{
    for (int i = 1; i <= count; i++) {
        const u8 block[] = {0, 3, 0, i, 123};
        assert(!submit(id, 2, 0, block, sizeof(block)));
        expect_tx(1, local, REMOTE, PORT, i == 5, block, sizeof(block));
    }
}

static void check_header_forms(void)
{
    const u32 headers[] = {PORT, 0xffff, 0xfffe, QRTR_PORT_CTRL};
    for (int t = 0; t < 4; ++t) {
        start(true);
        u32 local = request(1, PORT);
        push_blocks(1, local, 10);
        assert(submit(1, 2, 0, data, sizeof(data)) == -EAGAIN);
        statistics("0 0 0 0 0 0 1 10 10 1 0 0 1\n");
        resume_on(headers[t], t ? headers[t] : local);
        assert(files.peers[0].unconfirmed == 0);
        assert(!submit(1, 2, 0, data, sizeof(data)));
        expect_tx(1, local, REMOTE, PORT, false, data, sizeof(data));
        statistics(t ? "0 1 0 0 0 0 1 11 11 1 0 0 0\n" :
                       "1 0 0 0 0 0 1 11 11 1 0 0 0\n");
        resume_on(0xffff, 0xffff);
        assert(files.peers[0].unconfirmed == 1 && files.flow.other_control == 1);
        assert(!submit(1, 0, 0, NULL, 0));
        resume_on(0xffff, 0xffff);
        assert(files.flow.other_control == 2 && files.packets == 11);
    }
    puts("PASS direct and control ports, duplicates and closed transfers");
}

static void reject_other_flows(void)
{
    start(true);
    const u32 ctrl = QRTR_PORT_CTRL;
    const u32 a = request(1, PORT);
    push_blocks(1, a, 5);
    notify(REMOTE, ctrl, 1, ctrl, 7, REMOTE, PORT, 12);
    notify(REMOTE, ctrl, 1, ctrl, 6, REMOTE, PORT, 20);
    notify(REMOTE + 1, ctrl, 1, ctrl, 7, REMOTE, PORT, 20);
    notify(REMOTE, ctrl, 2, ctrl, 7, REMOTE, PORT, 20);
    notify(REMOTE, ctrl, 1, ctrl, 7, REMOTE + 1, PORT, 20);
    notify(REMOTE, ctrl, 1, ctrl, 7, REMOTE, PORT + 1, 20);
    resume_on(ctrl, a);
    resume_on(PORT, ctrl);
    assert(files.peers[0].unconfirmed == 5);
    statistics("0 0 2 4 2 0 1 5 5 0 0 0 0\n");

    /* Two active transfers on the same source port. A control notification
     * lacks a transfer port and cannot decide which waiter to release. */
    receive(1, REMOTE, PORT, 1, a, false, ack, sizeof(ack));
    take(1, ack, sizeof(ack));
    const u32 b = request(2, PORT);
    assert(a != b);
    push_blocks(2, b, 5);
    resume_on(ctrl, ctrl);
    assert(files.peers[0].unconfirmed == 5 && files.peers[1].unconfirmed == 5);
    statistics("0 0 2 4 2 1 2 10 10 0 0 0 0\n");
    resume_on(PORT, b);
    assert(files.peers[0].unconfirmed == 5 && files.peers[1].unconfirmed == 0);
    resume_on(ctrl, ctrl);
    assert(files.peers[0].unconfirmed == 0 && files.peers[1].unconfirmed == 0);
    statistics("1 1 2 4 2 1 2 10 10 0 0 0 0\n");
    puts("PASS no short, mixed-port, wrong-node, wrong-client or ambiguous release");
}

static void stalled_window(void)
{
    const u8 options[] = "\0\6blksize\0" "7680\0wsize\0" "4";
    u8 block[7684] = {0, 3};
    for (unsigned i = 4; i < sizeof(block); ++i)
        block[i] = (13 * i + 17) & 255;

    for (int reason = 1; reason <= 3; ++reason) {
        start(true);
        const u32 local = request(1, PORT);
        assert(!submit(1, 2, 0, options, sizeof(options)));
        expect_tx(1, local, REMOTE, PORT, false, options, sizeof(options));
        for (int i = 1; i <= 11; ++i) {
            if (i == 1 || i == 5 || i == 9) {
                const u8 confirmation[] = {0, 4, 0, i - 1};
                receive(1, REMOTE, PORT, 1, local, false, confirmation, 4);
                take(1, confirmation, 4);
            }
            if (i == 5 && reason != 1)
                resume_on(PORT, local);
            block[3] = i;
            const u32 len = i == 11 ? 516 : sizeof(block);
            const u32 final_offset = i == 11 ? 0 : 6000;
            for (u32 offset = 0; offset < final_offset; offset += 2000)
                assert(!submit(1, 1, offset, block + offset, 2000));
            if (i == 10) {
                fail_ul = reason == 2 ? -EAGAIN : 0;
                busy = reason == 3;
                for (int retry = 0; retry < 3; ++retry) {
                    assert(submit(1, 2, 6000, block + 6000, 1684) ==
                           (reason == 3 ? -EBUSY : -EAGAIN));
                    assert(files.token == 1 && files.buffered == 6000);
                    assert(!memcmp(files.block, block, 6000));
                    assert(files.flow.blocked == (u32)reason && files.packets == 10);
                    assert(!fault && !heap && sent == released);
                }
                if (reason == 1) {
                    statistics("0 0 0 0 0 0 1 10 9 3 0 0 1\n");
                    resume_on(0xffff, 0xffff);
                } else if (reason == 2) {
                    statistics("1 0 0 0 0 0 2 10 9 0 3 0 2\n");
                } else {
                    statistics("1 0 0 0 0 0 2 10 9 0 0 3 3\n");
                }
                fail_ul = 0;
                busy = false;
            }
            assert(!submit(1, 2, final_offset, block + final_offset, len - final_offset));
            expect_tx(1, local, REMOTE, PORT, i == 4 || (i == 9 && reason != 1), block, len);
            assert(!files.buffered && !files.flow.blocked && files.flow.data == (u32)i);
            zeroed(files.block, sizeof(files.block));
        }
        assert(files.packets == 12 && files.flow.data == 11);
        assert(!submit(1, 0, 0, NULL, 0));
    }
    puts("PASS stalled final fragment, distinct credit, MHI and lock counts, exact retry");
}

int main(void)
{
    assert(!original_suite());
    check_header_forms();
    reject_other_flows();
    stalled_window();
    radio_remove(&channel);
    zeroed(&files, sizeof(files));
    statistics("0 0 0 0 0 0 0 0 0 0 0 0 0\n");
    return 0;
}
