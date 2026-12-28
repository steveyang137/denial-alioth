// SPDX-License-Identifier: GPL-2.0-only
/* Use the existing synthetic peer and the candidate's original callbacks. */
#define main pr_transport_suite
#include "test-pr-transport.c"
#undef main

static void handoff(bool same_port, bool after_release)
{
    const u32 port = same_port ? PORT : PORT + 1;
    u8 bytes[sizeof(rrq) + 1];

    /* The tray candidate advertises the complete instance word 3. */
    start(false);
    hello();
    control(2, QRTR_PORT_CTRL, REMOTE, QRTR_PORT_CTRL, 0, 0, 0, 0);
    control(4, QRTR_PORT_CTRL, REMOTE, QRTR_PORT_CTRL, 4096, 3, 1, PR_PORT);
    assert(!files.head && !files.tail && !radio_state.ignored);

    receive(1, REMOTE, PORT, 1, PR_PORT, false, wrq, sizeof(wrq));
    take(1, wrq, sizeof(wrq));
    assert(files.peers[0].denied);
    const u32 old = files.peers[0].local;
    assert(!submit(1, 2, 0, denied, sizeof(denied)));
    expect_tx(1, old, REMOTE, PORT, false, denied, sizeof(denied));

    /* The refusal has completed. Only the order of the next RRQ and the
     * separate userspace release of the WRQ token varies here.
     */
    if (after_release)
        assert(!submit(1, 0, 0, NULL, 0));
    receive(1, REMOTE, port, 1, PR_PORT, false, rrq, sizeof(rrq));
    assert(files.head == 1 && files.tail == 2);
    if (!after_release)
        assert(!submit(1, 0, 0, NULL, 0));

    const u32 queued_port = files.queue[1].local;
    const ssize_t n = configuration_show(NULL, page);
    if (n > 0) {
        assert(n == 2 * sizeof(bytes) + 1 && page[n - 1] == '\n');
        assert(!hex2bin(bytes, page, sizeof(bytes)));
        assert(!memcmp(bytes + 1, rrq, sizeof(rrq)));
        assert(bytes[0] && bytes[0] <= PR_MAX);
        const struct pr_peer *peer = &files.peers[bytes[0] - 1];
        assert(peer->node == REMOTE && peer->port == port);
        assert(peer->local && peer->local != old && !peer->denied);
        assert(!submit(bytes[0], 0, 0, NULL, 0));
    } else {
        assert(n == -EAGAIN && same_port && !after_release);
        assert(queued_port == old && files.peers[0].local != old);
    }
    assert(files.head == files.tail && configuration_show(NULL, page) == -EAGAIN);
    zeroed(&files.queue[1], sizeof(files.queue[1]));
    assert(files.packets == 1 && sent == released && !fault && !heap && !radio_state.ignored);
    printf("port=%s rrq=%s_release refused=1 queued=1 delivered=%d stale=%d\n",
           same_port ? "same" : "different", after_release ? "after" : "before", n > 0, n < 0);
}

#ifndef RAM_TRIAL
int main(void)
{
    handoff(true, false);
    handoff(true, true);
    handoff(false, false);
    handoff(false, true);
    radio_remove(&channel);
    return 0;
}
#endif
