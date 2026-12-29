// SPDX-License-Identifier: GPL-2.0-only
/* Link the in-memory MHI fixture to the service via its real query callbacks.
 * No hardware, firmware or system calls to a kernel module.
 */
#include "test-live.c"

void mock_begin(void)
{
    begin_link();
}

const char *mock_link(void)
{
    int size = link_status_show(NULL, page);
    assert(size > 0 && (size_t)size < sizeof(page));
    page[size] = 0;
    return page;
}

int mock_send(u64 sent_ns, const u8 *text, size_t size)
{
    now_ns = sent_ns;
    if (size == 5 && !memcmp(text, "drop\n", 5)) {
        u32 k = S.index;
        assert(k < SERVICES && !S.active);
        int rc = query_store(NULL, "drop\n", 5);
        if (S.pending[k] == 5)
            resume(k, S.requests % 2);
        return rc == 5 ? 0 : rc;
    }
    assert(size == 17 || size == 25);
    assert(text[size - 1] == '\n');
    struct exchange x = {.n = (size - 1) / 2};
    assert(!hex2bin(x.query, (const char *)text, x.n));
    assert(next_id() == get_unaligned_le16(x.query + 2));
    return issue(&x, next_id());
}

const char *mock_reply(const u8 *reply, u32 length)
{
    u32 k = S.index;
    assert(S.active && k < SERVICES);
    receive(1, REMOTE, PORT + k, HOST_NODE, LOCAL_PORT + k, false, reply, length);
    int size = query_show(NULL, page);
    assert(size > 0 && (unsigned int)size == 2 * length + 1);
    page[size] = 0;
    return page;
}

void mock_end(u32 expected)
{
    assert(S.requests == expected && S.responses == expected);
    assert(!S.active && !S.length && S.monitoring && S.low_attempted && S.attempted);
    radio_remove(&channel);
    zeroed(&radio_state, sizeof(radio_state));
    zeroed(&files, sizeof(files));
    assert(!heap && !refs && !live && !radio_lock && sent == released);
}
