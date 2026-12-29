// SPDX-License-Identifier: GPL-2.0-only
/* Drive the real IPCR callbacks with in-memory MHI, synthetic QMI replies
 * and a deterministic monotonic clock. Never open a device.
 */
#include <stdint.h>
typedef uint64_t u64;
static u64 now_ns;
static u64 ktime_get_ns(void) { return now_ns; }

#define kfree_sensitive kfree
#define main file_transport_suite
#include "test-pr-transport.c"
#undef main

#ifdef NDEBUG
#error "Live IPCR replay requires assertions"
#endif

/* Four prefixes from the actual phone-side confirm_online and first signal.
 * The final five reads of the longest prefix are the monitoring sequence.
 */
struct exchange {
    u16 n, length;
    u8 query[12], reply[256];
};
static struct exchange prefix[4][24];
static const int counts[] = {24, 16, 16, 15};
static const u32 services[] = {11, 2, 3};
#define OBS(i) (&prefix[0][19 + (i)])
#define LOWER (&prefix[0][7])
#define ENABLE (&prefix[0][15])
#define SECOND 1000000000ULL
#define CTRL QRTR_PORT_CTRL
#define S radio_state

static u16 read_count(void)
{
    u8 buf[2];
    assert(fread(buf, 1, sizeof(buf), stdin) == sizeof(buf));
    return get_unaligned_le16(buf);
}

static void load_prefixes(void)
{
    for (int path = 0; path < 4; ++path) {
        assert(read_count() == counts[path]);
        for (int i = 0; i < counts[path]; i++) {
            struct exchange *x = &prefix[path][i];
            x->n = read_count();
            assert((x->n == 8 || x->n == 12) && fread(x->query, 1, x->n, stdin) == x->n);
            x->length = read_count();
            assert(x->length >= 7 && x->length <= sizeof(x->reply));
            assert(fread(x->reply, 1, x->length, stdin) == x->length);
            assert(get_unaligned_le16(x->query + 2) == i + 1);
            assert(!memcmp(x->query + 2, x->reply + 1, 4));
        }
    }
    assert(getchar() == EOF);
}

static void begin_link(void)
{
    start(true);
    now_ns = 7 * SECOND;
    for (u32 k = 0; k < SERVICES; k++) {
        const u8 server[20] = {4, 0, 0, 0, services[k], 0, 0, 0, 1, 0, 0, 0,
                               REMOTE, 0, 0, 0, PORT + k};
        receive(4, REMOTE, CTRL, HOST_NODE, CTRL, false, server, sizeof(server));
    }
    assert(S.count == 3 && !S.blocked && !S.monitoring && !S.requests);
    privileged = false;
    assert(file_stats_show(NULL, page) == -EPERM && query_show(NULL, page) == -EPERM);
    privileged = true;
    assert(file_stats_show(NULL, page) > 0 && strchr(page, '\n'));
}

/* A wire identifier is independent of the non-wrapping request counter. */
static u16 next_id(void)
{
    return S.requests % 65535U + 1;
}

static int issue(const struct exchange *x, u16 txn)
{
    u8 q[12];
    u32 sent_before = S.requests;
    memcpy(q, x->query, x->n);
    q[2] = txn;
    q[3] = txn >> 8;
    bin2hex(page, q, x->n);
    page[2 * x->n] = '\n';
    ssize_t rc = query_store(NULL, page, 2 * x->n + 1);
    assert(!locked && !refs && !radio_lock);
    if (rc < 0) {
        assert(S.requests == sent_before && sent == released);
        return rc;
    }
    assert(rc == 2 * x->n + 1 && S.requests == sent_before + 1 && S.active);
    assert(S.index < SERVICES && services[S.index] == q[0] && S.txn == txn);
    assert(S.pending[S.index] >= 1 && S.pending[S.index] <= 10);
    expect_tx(1, LOCAL_PORT + S.index, REMOTE, PORT + S.index,
              S.pending[S.index] == 5, q + 1, x->n - 1);
    assert(query_show(NULL, page) == -EAGAIN);
    return 0;
}

static void resume(u32 k, bool control_header)
{
    u8 body[20] = {7, 0, 0, 0, REMOTE, 0, 0, 0, PORT + k};
    receive(7, REMOTE, control_header ? CTRL : PORT + k, HOST_NODE,
            control_header ? CTRL : LOCAL_PORT + k, false, body, sizeof(body));
}

static void compact_resume(u32 k, u8 control_low)
{
    /* QRTR v2 has 16-bit header ports, including the legacy control alias. */
    const u8 packet[36] = {
        3, 7, 0, 0, 20, 0, 0, 0, REMOTE, 0, control_low, 255,
        HOST_NODE, 0, control_low, 255, 7, 0, 0, 0, REMOTE, 0, 0, 0, PORT + k,
    };
    struct mhi_result result = {0, sizeof(packet), pool[0]};
    memcpy(pool[0], packet, sizeof(packet));
    radio_dl(&channel, &result);
    assert(!fault && !S.pending[k]);
    zeroed(pool[0], RADIO_RX);
}

/* A real peer only confirms frames carrying CONFIRM_RX. The mock can
 * withhold this response to exercise the ten-packet stop.
 */
static void deliver(const struct exchange *x, int hold)
{
    u8 body[256], reply[256];
    u32 k = S.index;
    memcpy(body, x->reply, x->length);
    body[1] = S.txn;
    body[2] = S.txn >> 8;
    receive(1, REMOTE, PORT + k, HOST_NODE, LOCAL_PORT + k, false, body, x->length);
    assert(!fault && !S.active && S.requests == S.responses);
    assert(query_show(NULL, page) == 2 * x->length + 1);
    assert(!hex2bin(reply, page, x->length) && !memcmp(reply, body, x->length));
    assert(query_store(NULL, "drop\n", 5) == 5 && !S.length);
    if (S.pending[k] == 5 && (int)k != hold) {
        resume(k, S.requests % 2);
        assert(!S.pending[k]);
    }
}

static void exchange(const struct exchange *x)
{
    assert(!issue(x, next_id()));
    deliver(x, -1);
    assert(!S.blocked);
}

static void forbidden(void)
{
    const struct exchange scan = {.n = 8, .query = {3, 0, 0, 0, 0x21}};
    const struct exchange strength = {.n = 8, .query = {3, 0, 0, 0, 0x20}};
    const struct exchange connect = {.n = 8, .query = {1, 0, 0, 0, 0x20}};
    assert(issue(&scan, next_id()) == -EINVAL);
    assert(issue(&strength, next_id()) == -EINVAL);
    assert(issue(&connect, next_id()) == -EINVAL);
}

static void enter(int path)
{
    begin_link();
    for (int i = 0; i < counts[path]; i++) {
        struct exchange *x = &prefix[path][i];
        forbidden();
        if (i + 1 < counts[path])
            assert(issue(OBS(4), next_id()) == -EPERM);
        if (x != LOWER)
            assert(issue(LOWER, next_id()) == -EPERM);
        if (x->query[4] != 0x2e || x->query[11])
            assert(issue(ENABLE, next_id()) == -EPERM);
        exchange(x);
    }
    assert(S.requests == (u32)counts[path] && S.monitoring && !S.samples);
    assert(S.low_attempted == (path == 0) && S.attempted == (path != 3));
    assert(S.rechecking == (path == 3));
}

static void cycle(void)
{
    now_ns += 5 * SECOND;
    for (int i = 0; i < 5; ++i)
        exchange(OBS(i));
}

static void order_and_time(void)
{
    for (int path = 0; path < 4; path++) {
        enter(path);
        for (int i = 0; i < 2; ++i) {
            assert(issue(OBS(0), next_id()) == -EAGAIN);
            now_ns += 2 * SECOND - 1;
            assert(issue(OBS(0), next_id()) == -EAGAIN);
            ++now_ns;
            for (int j = 0; j < 5; ++j) {
                forbidden();
                assert(issue(LOWER, next_id()) == -EPERM);
                assert(issue(ENABLE, next_id()) == -EPERM);
                for (int wrong = 0; wrong < 5; wrong++)
                    if (wrong != j)
                        assert(issue(OBS(wrong), next_id()) == -EPERM);
                assert(issue(OBS(j), 0) == -EINVAL);
                assert(issue(OBS(j), S.txn) == -EINVAL);
                assert(issue(OBS(j), next_id() + 1) == -EINVAL);
                assert(!issue(OBS(j), next_id()));
                assert(issue(OBS(j), next_id()) == -EBUSY);
                deliver(OBS(j), -1);
            }
        }
        cycle();
        assert(S.monitoring && !S.blocked);
    }
    puts("PASS four Python initialization paths, read-only order, monotonic 2 s and one-shot gates");
}

static void stopped(void)
{
    now_ns += 60 * SECOND;
    assert(S.blocked);
    for (int i = 0; i < 5; ++i)
        assert(issue(OBS(i), next_id()) == -EPERM);
    assert(issue(LOWER, next_id()) == -EPERM);
    assert(issue(ENABLE, next_id()) == -EPERM);
}

static u8 *field(struct exchange *x, u8 tag)
{
    for (u32 i = 7; i + 3 <= x->length; i += 3 + get_unaligned_le16(x->reply + i + 1))
        if (x->reply[i] == tag) {
            assert(i + 3 + get_unaligned_le16(x->reply + i + 1) <= x->length);
            return x->reply + i + 3;
        }
    abort();
}

static void reject(const struct exchange *bad)
{
    assert(!issue(bad, next_id()));
    deliver(bad, -1);
    stopped();
}

static void errors(void)
{
    for (int i = 0; i < 24; ++i) {
        begin_link();
        for (int j = 0; j < i; ++j)
            exchange(&prefix[0][j]);
        struct exchange bad = prefix[0][i];
        u8 *result = field(&bad, 2);
        result[0] = 1;
        result[2] = 74;
        reject(&bad);
    }

    for (int i = 0; i < 5; ++i) {
        enter(0);
        now_ns += 5 * SECOND;
        for (int j = 0; j < i; ++j)
            exchange(OBS(j));
        assert(!issue(OBS(i), next_id()));
        assert(query_store(NULL, "drop\n", 5) == 5);
        assert(!S.active && S.requests == S.responses + 1);
        stopped();
    }

    for (int t = 0; t < 10; t++) {
        int i = t / 2;
        struct exchange bad = *OBS(i);
        enter(0);
        now_ns += 5 * SECOND;
        for (int j = 0; j < i; j++)
            exchange(OBS(j));
        switch (t) {
        case 0: field(&bad, 16)[9] = 1; break;   /* card present */
        case 1: field(&bad, 16)[20] = 1; break;  /* app in second slot */
        case 2: field(&bad, 16)[11] = 2; break;  /* physical insertion */
        case 3: field(&bad, 16)[10] = 1; break;  /* ID attached */
        case 4: field(&bad, 1)[0] = 1; break;    /* no longer online */
        case 5: {
            const u8 locked[] = {17, 1, 0, 1};
            memcpy(bad.reply + bad.length, locked, sizeof(locked));
            bad.length += sizeof(locked);
            bad.reply[5] = bad.length - 7;
            break;
        }
        case 6: field(&bad, 1)[0] = 1; break;    /* registered */
        case 7: field(&bad, 1)[0] = 3; break;    /* denied */
        case 8: field(&bad, 2)[2] = 69; break;   /* restricted */
        case 9: bad.reply[7] = 99; break;        /* missing result */
        }
        reject(&bad);
    }
    enter(0);
    now_ns += 5 * SECOND;
    for (int i = 0; i < 4; ++i)
        exchange(OBS(i));
    struct exchange absent = *OBS(4);
    assert(absent.reply[7] == 2);
    absent.length = 14;
    absent.reply[5] = 7;
    exchange(&absent); /* Valid reply, no received power reported. */
    cycle();

    /* Removal of a selected service terminates the actual MHI client. */
    const u8 removed[20] = {5, 0, 0, 0, 11, 0, 0, 0, 1, 0, 0, 0,
                            REMOTE, 0, 0, 0, PORT};
    receive(5, REMOTE, CTRL, HOST_NODE, CTRL, false, removed, sizeof(removed));
    assert(fault == -ESTALE && query_show(NULL, page) == -ENODEV);
    assert(issue(OBS(0), next_id()) == -ENODEV);
    puts("PASS initialization and monitor errors, timeouts, slot/mode/registration loss, absent power");
}

static void malformed_credits(u32 k)
{
    u32 port = PORT + k;
    for (int i = 0; i < 11; i++) {
        u8 body[20] = {7, 0, 0, 0, REMOTE, 0, 0, 0, port};
        if (i == 0) body[0] = 6;
        if (i == 1) body[4]++;
        if (i == 2) body[8] += 8;
        receive(7, REMOTE + (i == 3), i == 4 ? CTRL : port + (i == 5),
                HOST_NODE + (i == 6), i == 7 ? CTRL : LOCAL_PORT + k + (i == 8),
                i == 10, body, i == 9 ? 12 : sizeof(body));
        assert(S.pending[k] == 10);
    }
}

static void flow_credit(void)
{
    for (u32 held = 0; held < SERVICES; ++held) {
        enter(0);
        for (int i = 0; i < 60; i++) {
            struct exchange *x = OBS(i % 5);
            if (i % 5 == 0)
                now_ns += 5 * SECOND;
            if (S.pending[held] == 10 && x->query[0] == services[held]) {
                assert(issue(x, next_id()) == -EDQUOT);
                malformed_credits(held);
                assert(issue(x, next_id()) == -EDQUOT);
                if (held == UIM) {
                    /* The file client and QMI share a remote port and
                     * both requested confirmation on packet five. */
                    u32 local = request(1, PORT);
                    for (int n = 1; n <= 5; n++) {
                        assert(!submit(1, 2, 0, data, sizeof(data)));
                        expect_tx(1, local, REMOTE, PORT, n == 5, data, sizeof(data));
                    }
                    resume(held, true);
                    assert(files.flow.ambiguous == 1 && files.peers[0].unconfirmed == 5);
                    assert(S.pending[held] == 10);
                    resume(held, false);
                    assert(!S.pending[held] && files.peers[0].unconfirmed == 5);
                    resume(held, true);
                    assert(!files.peers[0].unconfirmed);
                    assert(!submit(1, 0, 0, NULL, 0));
                } else {
                    compact_resume(held, held == DMS ? 0xfe : 0xff);
                }
                assert(!S.pending[held]);
                exchange(x);
                resume(held, true);
                resume(held, false);
                assert(S.pending[held] == 1); /* No new confirmation requested. */
                break;
            }
            assert(i < 59 && !issue(x, next_id()));
            deliver(x, held);
        }
    }
    puts("PASS matched direct/control RESUME_TX, all three 5/10 limits and shared file-port ambiguity");
}

static void wrap(void)
{
    enter(0);
    for (int i = 0; i < 13110; ++i)
        cycle();
    assert(S.requests == 65574 && S.responses == 65574 && S.txn == 39);
    assert(link_status_show(NULL, page) > 0 && strstr(page, "sent=65574 answers=65574 "));
    /* Simulate the last counter value without generating billions of frames. */
    S.requests = S.responses = UINT32_MAX - 1;
    S.txn = 65534;
    now_ns += 5 * SECOND;
    exchange(OBS(0));
    assert(S.requests == UINT32_MAX && S.responses == UINT32_MAX && S.txn == 65535);
    assert(issue(OBS(1), 1) == -EDQUOT);
    puts("PASS 65574 successful transactions, 65535 to 1 wrap and terminal u32 counters");
}

int main(void)
{
    load_prefixes();
    assert(!file_transport_suite());
    order_and_time();
    errors();
    flow_credit();
    wrap();
    radio_remove(&channel);
    zeroed(&radio_state, sizeof(radio_state));
    zeroed(&files, sizeof(files));
    assert(!heap && !refs && !live && !radio_lock && sent == released);
    return 0;
}
