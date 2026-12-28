// SPDX-License-Identifier: GPL-2.0-only
/* In-process boundary between the synthetic MHI peer and the Python trial. */
#include "test-flow-transport.c"

void peer_begin(void)
{
    start(true);
}

void peer_receive(const u8 *buf, unsigned n)
{
    assert(n >= 2 && n <= PR_RX);
    const u32 port = buf[1] <= 2 ? PR_PORT : files.peers[0].local;
    assert(port);
    receive(1, REMOTE, PORT, 1, port, false, buf, n);
    take(1, buf, n);
}

int peer_segment(const char *buf, unsigned n)
{
    return configuration_store(NULL, buf, n);
}

void peer_check(const u8 *buf, unsigned n, int legacy)
{
    if (!n) {
        zeroed(&files.peers[0], sizeof(files.peers[0]));
        assert(!files.buffered && sent == released);
        return;
    }
    struct pr_peer *p = &files.peers[0];
    const bool confirm = p->unconfirmed == 5;
    expect_tx(1, p->local, REMOTE, PORT, confirm, buf, n);
    if (confirm) {
        if (legacy)
            resume_on(0xffff, 0xffff);
        else
            resume_on(PORT, p->local);
        assert(!p->unconfirmed);
    }
    assert(!fault && !refs && !heap && !locked && !radio_lock);
}

const char *peer_results(void)
{
    assert(files.head == files.tail && !files.buffered && !files.peers[0].local);
    assert(!radio_state.requests && !radio_state.responses && !fault && !heap);
    assert(!files.rrq.stale && files.rrq.queued == files.rrq.delivered);
    assert(!files.flow.credit_waits && !files.flow.queue_waits && !files.flow.lock_waits);
    assert(file_stats_show(NULL,page)>0);
    radio_remove(&channel);
    zeroed(&files, sizeof(files));
    return page;
}
