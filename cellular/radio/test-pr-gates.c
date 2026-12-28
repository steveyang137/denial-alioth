// SPDX-License-Identifier: GPL-2.0-only
/* Synthetic K40 UIM, DMS and NAS traffic. The fixture includes the actual
 * candidate ipcr-wire.h and its pr-gates.h, without any device I/O.
 */
#include "fixture.inc"

#ifdef NDEBUG
#error "The gate checks require assertions"
#endif

enum { LOGICAL = 0x2f, PHYSICAL = 0x47, GET_MODE = 0x2d, SET_ONLINE = 0x2e, SCAN = 0x21 };
static const u8 success[] = {2, 4, 0, 0, 0, 0, 0};
static const u8 error[] = {2, 4, 0, 1, 0, 74, 0};
static const u8 valid[] = {18, 3, 0, 2, 1, 1};
static const u8 physical[] = {
    2, 4, 0, 0, 0, 0, 0,
    16, 21, 0, 2,
    1, 0, 0, 0, 1, 0, 0, 0, 1, 0,   /* absent, active, no ID */
    1, 0, 0, 0, 0, 0, 0, 0, 0, 0,   /* absent, inactive, no ID */
};

static void begin(void)
{
    reset();
    peers(MODEM);
}

static int issue(u8 service, u16 msg)
{
    u16 txn = s.txn + 1;
    u8 request[] = {service, 0, txn, txn >> 8, msg, msg >> 8, 0, 0, 1, 1, 0, 0};
    u32 size = msg == SET_ONLINE ? 12 : 8;
    if (size == 12)
        request[6] = 4;
    int rc = ipcr_request(&s, request, size, tx);
    if (rc > 0) {
        assert(rc == (size == 8 ? 40 : 44));
        assert(get_unaligned_le32(tx + 20) == size - 1);
        assert(!memcmp(tx + 32, request + 1, size - 1) && !tx[rc - 1]);
        assert(s.active && s.txn == txn && s.message == msg);
    }
    return rc;
}

static void accept(const u8 *fields, u16 n)
{
    reply(fields, n);
    /* Keep the policy checks independent of the per-service QRTR quota. */
    if (s.pending[s.index] >= 5) {
        const u32 data[] = {7, MODEM, s.ports[s.index], 0, 0};
        u32 len = frame(7, MODEM, s.ports[s.index], LOCAL_PORT + s.index, false, 20);
        words(rx + 32, data, 5);
        assert(!ipcr_receive(&s, rx, len, tx) && !s.pending[s.index]);
    }
    ipcr_clear(&s);
}

static void exchange(u8 service, u16 msg, const u8 *fields, u16 n)
{
    assert(issue(service, msg) > 0);
    accept(fields, n);
}

static void denied(void)
{
    u32 before = s.requests;
    assert(!s.active);
    assert(issue(MODE, SET_ONLINE) == -EPERM);
    assert(issue(NETWORK, SCAN) == -EPERM);
    assert(s.requests == before && !s.active);
}

static void logical_empty(void)
{
    u8 both[sizeof(empty) + sizeof(valid)];
    memcpy(both, empty, sizeof(empty));
    memcpy(both + sizeof(empty), valid, sizeof(valid));
    exchange(CARD, LOGICAL, both, sizeof(both));
}

static void mode(u8 state, u16 mask, u8 restricted)
{
    u8 fields[] = {1, 1, 0, state, 2, 4, 0, 0, 0, 0, 0,
                   16, 2, 0, mask, mask >> 8, 17, 1, 0, restricted};
    exchange(MODE, GET_MODE, fields, sizeof(fields));
}

static void sample(u8 state)
{
    logical_empty();
    exchange(CARD, PHYSICAL, physical, sizeof(physical));
    mode(state, 0, 0);
}

static void fixed_messages(void)
{
    unsigned queries = 0, changes = 0;
    const u8 service[] = {CARD, MODE, NETWORK};
    for (unsigned k = 0; k < SERVICES; k++) {
        for (unsigned id = 0; id <= UINT16_MAX; id++) {
            bool query = k == UIM ? (id == LOGICAL || id == PHYSICAL) :
                         k == DMS ? id == GET_MODE :
                         (id == 32 || id == 33 || id == 36 || id == 79);
            u8 q[] = {service[k], 0, 1, 0, id, id >> 8, 0, 0, 1, 1, 0, 0};
            assert(pr_valid_query(k, q, 8, id) == query);
            queries += query;
            q[6] = 4;
            bool change = k == DMS && id == SET_ONLINE;
            assert(pr_valid_query(k, q, 12, id) == change);
            changes += change;
        }
    }
    assert(queries == 7 && changes == 1);
    begin();
    sample(3);
    sample(3);
    /* Test the complete transmit path, with a fresh transaction and both
     * independent card gates satisfied. Any change in this TLV must fail. */
    u8 q[] = {MODE, 0, s.txn + 1, 0, SET_ONLINE, 0, 4, 0, 1, 1, 0, 0};
    for (unsigned i = 6; i < sizeof(q); ++i) {
        u8 saved = q[i];
        for (int v = 0; v <= UINT8_MAX; v++) {
            if (saved == v)
                continue;
            q[i] = v;
            assert(ipcr_request(&s, q, sizeof(q), tx) == -EINVAL);
        }
        q[i] = saved;
    }
    for (int v = 0; v <= UINT8_MAX; v++) {
        if (v == MODE)
            continue;
        q[0] = v;
        assert(ipcr_request(&s, q, sizeof(q), tx) == -EINVAL);
    }
    q[0] = MODE;
    for (unsigned n = 0; n < sizeof(q); ++n)
        assert(ipcr_request(&s, q, n, tx) == -EINVAL && !s.attempted);
    q[1] = 2;
    assert(ipcr_request(&s, q, sizeof(q), tx) == -EINVAL && !s.attempted);
    assert(issue(MODE, SET_ONLINE) == 44);
    puts("PASS seven reads and exactly one fixed online request format");
}

static void ordered_groups(void)
{
    for (u8 state = 0; state <= 3; state += 3) {
        begin();
        denied();
        sample(state);
        denied();
        logical_empty();
        mode(state, 0, 0);                 /* no physical response */
        denied();
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
        mode(state, 0, 0);                 /* no logical response */
        denied();
        sample(state);
        denied();
        sample(state);
        assert(pr_can_request(&s));
        logical_empty();                  /* previous DMS result is stale */
        denied();
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
        denied();
        mode(state, 0, 0);
        assert(pr_can_request(&s));
    }
    puts("PASS ordered two-sample gate, partial groups and stale mode");
}

static void rejected_cards(u16 msg, const u8 *fields, u16 n)
{
    begin();
    sample(3);
    if (msg == PHYSICAL)
        logical_empty();
    exchange(CARD, msg, fields, n);
    assert(!s.samples);
    denied();
    if (msg == LOGICAL)
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
    mode(0, 0, 0);
    denied();
}

static void card_checks(void)
{
    u8 b[sizeof(empty) + 2 * sizeof(valid)];
    /* These offsets are the count and card-state/application bytes of the
     * legacy array. A single reported empty slot is insufficient on K40. */
    const unsigned legacy[] = {3, 5, 8, 18, 19, 24, 25, 30};
    for (unsigned i = 0; i < sizeof(legacy) / sizeof(legacy[0]); i++) {
        memcpy(b, empty, sizeof(empty));
        b[legacy[i]] ^= 1;
        rejected_cards(LOGICAL, b, sizeof(empty));
    }
    memcpy(b, empty, sizeof(empty));
    b[19] = b[25] = 2;
    b[23] = b[29] = 3;                   /* two NO_ATR errors are not absence */
    rejected_cards(LOGICAL, b, sizeof(empty));
    memcpy(b, empty, sizeof(empty));
    b[8] = 15;
    b[18] = 1;
    rejected_cards(LOGICAL, b, sizeof(empty) - 6);
    memcpy(b, empty, sizeof(empty));
    for (unsigned i = 1; i < sizeof(valid); ++i) {
        memcpy(b + sizeof(empty), valid, sizeof(valid));
        b[sizeof(empty) + i] ^= 1;
        rejected_cards(LOGICAL, b, sizeof(empty) + sizeof(valid));
    }
    memcpy(b + sizeof(empty), valid, sizeof(valid));
    memcpy(b + sizeof(empty) + sizeof(valid), valid, sizeof(valid));
    rejected_cards(LOGICAL, b, sizeof(b));
    assert(sizeof(physical) == sizeof(empty));
    for (unsigned i = 11; i < sizeof(physical); i += 10) {
        const u32 invalid[] = {0, 2, 3, 257, 0xffffffff};
        for (unsigned j = 0; j < sizeof(invalid) / sizeof(invalid[0]); j++) {
            memcpy(b, physical, sizeof(physical));
            put_unaligned_le32(invalid[j], b + i);
            rejected_cards(PHYSICAL, b, sizeof(physical));
        }
        memcpy(b, physical, sizeof(physical));
        put_unaligned_le32(2, b + i + 4);
        rejected_cards(PHYSICAL, b, sizeof(physical));
        memcpy(b, physical, sizeof(physical));
        b[i + 9] = 1;
        rejected_cards(PHYSICAL, b, sizeof(physical));
    }
    memcpy(b, physical, sizeof(physical));
    b[8] = 11;
    b[10] = 1;
    rejected_cards(PHYSICAL, b, sizeof(physical) - 10);
    memcpy(b, physical, sizeof(physical));
    b[8] = 22;
    b[30] = 1;
    b[31] = 0;                            /* declared and supplied nonempty ID */
    rejected_cards(PHYSICAL, b, sizeof(physical) + 1);
    rejected_cards(LOGICAL, error, sizeof(error));
    rejected_cards(PHYSICAL, error, sizeof(error));
    puts("PASS logical validity, physical status, both slots, errors and ID lengths");
}

static void dms_checks(void)
{
    for (unsigned i = 0; i < 18; ++i) {
        begin();
        sample(3);
        logical_empty();
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
        u16 mask = i < 16 ? 1U << i : 0;
        mode(i & 1 ? 3 : 0, mask, i < 16 ? 0 : i - 15);
        assert(s.blocked);
        denied();
        sample(0);
        sample(0);
        denied();
    }
    for (unsigned i = 0; i <= UINT8_MAX; ++i) {
        if (i == 0 || i == 1 || i == 3)
            continue;
        begin();
        sample(0);
        sample(i);
        denied();
    }
    const u8 extra[][5] = {
        {1, 1, 0, 0}, {16, 1, 0, 0}, {17, 2, 0, 0, 0}, {2, 4, 0, 0, 0},
    };
    for (unsigned i = 0; i < sizeof(extra) / sizeof(extra[0]); ++i) {
        begin();
        sample(3);
        logical_empty();
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
        u8 fields[sizeof(online) + 5];
        memcpy(fields, online, sizeof(online));
        memcpy(fields + sizeof(online), extra[i], 5);
        exchange(MODE, GET_MODE, fields, sizeof(online) + (i < 2 ? 4 : 5));
        denied();
    }
    puts("PASS all offline mask bits, hardware restriction, malformed TLVs and modes");
}

static void online_and_scan(void)
{
    for (u8 state = 0; state <= 3; ++state) {
        if (state == 2)
            continue;
        begin();
        sample(state);
        sample(state);
        if (state) {
            assert(issue(NETWORK, SCAN) == -EPERM);
            assert(issue(MODE, SET_ONLINE) == 44 && s.attempted);
            assert(!s.samples && !s.online);
            accept(success, sizeof(success));
            denied();
            sample(0);
            denied();
            sample(0);
        }
        assert(issue(MODE, SET_ONLINE) == -EPERM);
        assert(issue(NETWORK, SCAN) == 40 && s.scanned);
        accept(success, sizeof(success));
        denied();
        sample(0);
        sample(0);
        denied();
    }
    begin();
    for (int i = 0; i < 2; ++i) {
        /* Legacy responses may omit the optional validity and reason TLVs. */
        exchange(CARD, LOGICAL, empty, sizeof(empty));
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
        exchange(MODE, GET_MODE, online, sizeof(online));
    }
    exchange(NETWORK, SCAN, success, sizeof(success));
    sample(3);
    sample(3);
    denied();                            /* never change mode after searching */
    puts("PASS single online attempt, two fresh confirmations and single search");
}

static void interrupted_group(void)
{
    const u8 messages[] = {LOGICAL, PHYSICAL, GET_MODE};
    const u8 *data[] = {empty, physical, online};
    const u16 sizes[] = {sizeof(empty), sizeof(physical), sizeof(online)};
    for (int i = 0; i < 3; ++i) {
        begin();
        sample(0);
        sample(0);
        if (i >= 1)
            logical_empty();
        if (i == 2)
            exchange(CARD, PHYSICAL, physical, sizeof(physical));
        assert(issue(i == 2 ? MODE : CARD, messages[i]) == 40);
        assert(issue(NETWORK, SCAN) == -EBUSY);
        assert(issue(MODE, SET_ONLINE) == -EBUSY);
        u32 n = answer(data[i], sizes[i], false);
        u32 before = s.responses;
        ipcr_clear(&s);                   /* lost response during group three */
        assert(!s.samples && !s.stage && !s.clear);
        assert(!ipcr_receive(&s, rx, n, tx) && s.responses == before);
        denied();
        sample(0);
        denied();
        sample(0);
        assert(issue(NETWORK, SCAN) == 40);
    }
    puts("PASS interrupted third group drops prior permission and rejects late replies");
}

static void interruption(void)
{
    begin();
    sample(3);
    sample(3);
    assert(issue(MODE, SET_ONLINE) == 44);
    accept(error, sizeof(error));
    assert(s.blocked);
    sample(0);
    sample(0);
    denied();

    begin();
    sample(1);
    sample(1);
    assert(issue(MODE, SET_ONLINE) == 44);
    ipcr_clear(&s);                       /* timeout cannot grant a retry */
    denied();
    sample(1);
    sample(1);
    denied();

    begin();
    sample(3);
    sample(3);
    exchange(MODE, SET_ONLINE, success, sizeof(success));
    sample(3);
    sample(3);
    denied();                            /* acknowledgement but still offline */

    begin();
    sample(0);
    sample(0);
    assert(issue(NETWORK, SCAN) == 40);
    ipcr_clear(&s);
    denied();
    puts("PASS failed acknowledgements and timed-out attempts remain spent");
}

int main(void)
{
    fixed_messages();
    ordered_groups();
    card_checks();
    dms_checks();
    online_and_scan();
    interrupted_group();
    interruption();
    return 0;
}
