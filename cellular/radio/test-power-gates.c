// SPDX-License-Identifier: GPL-2.0-only
/* Use the real IPCR implementation and the existing in-memory QRTR peer. */
#define main previous_gate_suite
#include "test-pr-gates.c"
#undef main

enum { SERVING = 0x24, SIGNAL = 0x4f, STRENGTH = 0x20 };

static int lower(void)
{
    u16 txn = s.txn + 1;
    const u8 q[] = {MODE, 0, txn, txn >> 8, SET_ONLINE, 0, 4, 0, 1, 1, 0, 1};
    int rc = ipcr_request(&s, q, sizeof(q), tx);
    if (rc > 0) {
        assert(rc == 44 && get_unaligned_le32(tx + 20) == 11);
        assert(!memcmp(tx + 32, q + 1, 11) && !tx[43]);
        assert(s.active && s.txn == txn && s.message == SET_ONLINE);
    }
    return rc;
}

static void none_allowed(void)
{
    u32 before = s.requests;
    denied();
    assert(lower() == -EPERM && !s.active && before == s.requests);
}

static void serving(u8 registration)
{
    u8 fields[] = {2, 4, 0, 0, 0, 0, 0, 1, 6, 0, registration, 0, 0, 0, 1, 8};
    exchange(NETWORK, SERVING, fields, sizeof(fields));
}

static void pair(u8 state)
{
    /* Mix empty and NO_ATR logical reports, keeping the physical checks. */
    u8 logical[sizeof(empty) + sizeof(valid)];
    memcpy(logical, empty, sizeof(empty));
    memcpy(logical + sizeof(empty), valid, sizeof(valid));
    logical[19] = logical[25] = 2;
    logical[23] = logical[29] = 3;
    exchange(CARD, LOGICAL, logical, sizeof(logical));
    exchange(CARD, PHYSICAL, physical, sizeof(physical));
    mode(state, 0, 0);
    none_allowed();
    sample(state);
    none_allowed();
    assert(s.samples == 2 && s.mode == state && !s.blocked);
}

static void ready_for(u8 state, u8 registration)
{
    pair(state);
    serving(registration);
    assert(pr_can_request(&s));
}

static void fresh_start(void)
{
    assert(!s.samples && !s.stage && !s.unregistered && !s.online);
    assert(!s.clear && !s.empty && !s.physical);
    none_allowed();
}

static void transitions(void)
{
    /* Every admitted path, with both acceptable serving-system states. */
    const u8 states[] = {0, 1, 3, 5};
    for (unsigned int i = 0; i < sizeof(states); ++i) {
        for (u8 reg = 0; reg <= 2; reg += 2) {
            u8 state = states[i];
            begin();
            ready_for(state, reg);
            if (state == 5) {
                denied(); /* Mode 5 never grants an online request. */
                assert(lower() == 44 && s.low_attempted && !s.attempted);
                accept(success, sizeof(success));
                fresh_start();
                ready_for(1, reg);
            }
            assert(lower() == -EPERM);
            if (state != 0) {
                assert(issue(NETWORK, SCAN) == -EPERM);
                assert(issue(MODE, SET_ONLINE) == 44 && s.attempted);
                accept(success, sizeof(success));
                fresh_start();
                ready_for(0, reg);
            } else if (reg == 2) {
                /* The userspace trial refreshes the already-online pair. */
                ready_for(0, reg);
            }
            assert(lower() == -EPERM && issue(MODE, SET_ONLINE) == -EPERM);
            assert(issue(NETWORK, SCAN) == 40 && s.scanned && !s.unregistered);
            accept(success, sizeof(success));
            none_allowed();
            serving(0);
            exchange(NETWORK, SIGNAL, error, sizeof(error));
            exchange(NETWORK, STRENGTH, success, sizeof(success));
            if (state == 5) {
                assert(s.requests == 27 && s.responses == 27);
                assert(issue(CARD, LOGICAL) == -EDQUOT);
            } else {
                none_allowed();
            }
        }
    }
}

static void fixed_queries(void)
{
    for (int k = 0; k < SERVICES; ++k) {
        for (unsigned id = 0; id <= UINT16_MAX; ++id) {
            u8 q[] = {0, 0, 1, 0, id, id >> 8, 0, 0, 1, 1, 0, 0};
            bool read = k == UIM ? (id == LOGICAL || id == PHYSICAL) :
                        k == DMS ? id == GET_MODE :
                        (id == SERVING || id == SIGNAL || id == STRENGTH || id == SCAN);
            assert(pr_valid_query(k, q, 8, id) == read);
            q[6] = 4;
            for (int v = 0; v <= 1; ++v) {
                q[11] = v;
                assert(pr_valid_query(k, q, 12, id) == (k == DMS && id == SET_ONLINE));
            }
        }
    }
    begin();
    ready_for(5, 2);
    u8 q[] = {MODE, 0, s.txn + 1, 0, SET_ONLINE, 0, 4, 0, 1, 1, 0, 1};
    for (unsigned i = 6; i < sizeof(q); ++i) {
        u8 saved = q[i];
        for (unsigned value = 0; value <= UINT8_MAX; ++value) {
            if (value == saved || (i == 11 && !value))
                continue;
            q[i] = value;
            assert(ipcr_request(&s, q, sizeof(q), tx) == -EINVAL);
        }
        q[i] = saved;
    }
    for (unsigned n = 0; n < sizeof(q); ++n)
        assert(ipcr_request(&s, q, n, tx) == -EINVAL);
    assert(!s.low_attempted && !s.attempted && s.requests == 7);
}

static void rejected_serving(const u8 *data, u16 n)
{
    begin();
    ready_for(5, 2);
    exchange(NETWORK, SERVING, data, n);
    assert(!s.unregistered && s.blocked);
    none_allowed();
    sample(5);
    sample(5);
    serving(0);
    none_allowed();
}

static void registration_checks(void)
{
    u8 fields[] = {1, 5, 0, 2, 0, 0, 0, 0, 2, 4, 0, 0, 0, 0, 0};
    begin();
    pair(3);
    exchange(NETWORK, SERVING, fields, sizeof(fields));
    assert(pr_can_request(&s));
    exchange(NETWORK, SIGNAL, error, sizeof(error));
    none_allowed();
    serving(0);
    assert(issue(MODE, SET_ONLINE) == 44);
    for (unsigned n = 0; n < sizeof(fields); ++n)
        rejected_serving(fields, n);
    for (unsigned state = 0; state <= UINT8_MAX; ++state) {
        if (state == 0 || state == 2)
            continue;
        fields[3] = state;
        rejected_serving(fields, sizeof(fields));
    }
    fields[3] = 2;
    fields[7] = 1; /* Radio count does not fit the TLV. */
    rejected_serving(fields, sizeof(fields));
    fields[7] = 0;
    fields[11] = 1;
    fields[13] = 74;
    rejected_serving(fields, sizeof(fields));
    fields[11] = fields[13] = 0;
    u8 duplicate[2 * sizeof(fields)];
    memcpy(duplicate, fields, sizeof(fields));
    memcpy(duplicate + sizeof(fields), fields, sizeof(fields));
    rejected_serving(duplicate, sizeof(duplicate));
    rejected_serving(duplicate, sizeof(fields) + 1);
    rejected_serving(success, sizeof(success));
    begin();
    ready_for(1, 0);
    assert(issue(NETWORK, SERVING) == 40 && !s.unregistered);
    ipcr_clear(&s);
    assert(s.blocked);
    none_allowed();
}

static void incomplete_or_mixed(void)
{
    /* Cover every second mode, including mixed and unsupported pairs. */
    const u8 first[] = {0, 1, 3, 5};
    for (unsigned i = 0; i < sizeof(first); ++i) {
        for (unsigned next = 0; next <= UINT8_MAX; ++next) {
            if (next == first[i])
                continue;
            begin();
            sample(first[i]);
            sample(next);
            serving(0);
            assert(s.blocked);
            none_allowed();
        }
    }
    for (int i = 0; i < 9; ++i) {
        begin();
        sample(5);
        u8 cards[sizeof(empty)];
        memcpy(cards, empty, sizeof(cards));
        switch (i) {
        case 0: mode(5, 0, 0); break;
        case 1: logical_empty(); mode(5, 0, 0); break;
        case 2: exchange(CARD, PHYSICAL, physical, sizeof(physical)); break;
        case 3: logical_empty(); logical_empty(); break;
        case 4: exchange(CARD, LOGICAL, error, sizeof(error)); break;
        case 5: logical_empty(); exchange(CARD, PHYSICAL, error, sizeof(error)); break;
        case 6: cards[24] = 1; exchange(CARD, LOGICAL, cards, sizeof(cards)); break;
        case 7: cards[25] = 1; exchange(CARD, LOGICAL, cards, sizeof(cards)); break;
        case 8: serving(2); break;
        }
        sample(5);
        sample(5);
        serving(0);
        assert(s.blocked);
        none_allowed();
    }
    for (int i = 11; i <= 21; i += 10) {
        for (int j = 0; j < 3; ++j) {
            begin();
            sample(5);
            logical_empty();
            u8 slots[sizeof(physical)];
            memcpy(slots, physical, sizeof(slots));
            slots[i + (j == 0 ? 0 : j == 1 ? 4 : 9)] = 2;
            exchange(CARD, PHYSICAL, slots, sizeof(slots));
            mode(5, 0, 0);
            serving(2);
            assert(s.blocked);
            none_allowed();
        }
    }
    begin();
    ready_for(0, 0);
    sample(5);
    sample(5);
    serving(2);
    assert(s.blocked);
    none_allowed();
}

static void restricted(void)
{
    for (unsigned bit = 0; bit <= 16; ++bit) {
        begin();
        sample(5);
        logical_empty();
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
        mode(5, bit < 16 ? 1U << bit : 0, bit == 16);
        serving(0);
        assert(s.blocked);
        none_allowed();
    }
    const u8 codes[] = {69, 79, 82, 83, 98, 115};
    for (unsigned i = 0; i < sizeof(codes); ++i) {
        begin();
        pair(0);
        u8 restricted_error[] = {2, 4, 0, 1, 0, codes[i], 0};
        exchange(NETWORK, SIGNAL, restricted_error, sizeof(restricted_error));
        serving(2);
        assert(s.blocked);
        none_allowed();
    }
}

static void spent(void)
{
    for (int op = 0; op < 3; ++op) {
        for (int timeout = 0; timeout <= 1; ++timeout) {
            begin();
            ready_for(op == 0 ? 5 : op == 1 ? 1 : 0, 2);
            if (!op)
                assert(lower() == 44);
            else if (op == 1)
                assert(issue(MODE, SET_ONLINE) == 44);
            else
                assert(issue(NETWORK, SCAN) == 40);
            assert(lower() == -EBUSY && issue(MODE, SET_ONLINE) == -EBUSY);
            if (timeout) {
                u32 len = answer(success, sizeof(success), false);
                u32 responses = s.responses;
                ipcr_clear(&s);
                assert(!ipcr_receive(&s, rx, len, tx) && s.responses == responses);
            } else {
                accept(error, sizeof(error));
            }
            assert(op == 2 ? s.scanned : s.blocked);
            sample(0);
            sample(0);
            serving(0);
            none_allowed();
        }
    }
    const u8 states[] = {0, 1, 3, 5};
    for (int low = 0; low <= 1; ++low) {
        for (unsigned i = 0; i < sizeof(states); ++i) {
            if (states[i] == low)
                continue;
            begin();
            ready_for(low ? 5 : 3, 0);
            assert((low ? lower() : issue(MODE, SET_ONLINE)) == 44);
            accept(success, sizeof(success));
            sample(states[i]);
            sample(states[i]);
            serving(2);
            assert(s.blocked);
            none_allowed();
        }
    }
}

static void bounds(void)
{
    begin();
    for (int i = 0; i < 10; ++i) {
        assert(issue(NETWORK, SIGNAL) == 40);
        assert(get_unaligned_le32(tx + 16) == (i == 4));
        reply(success, sizeof(success));
        ipcr_clear(&s);
    }
    assert(issue(NETWORK, SERVING) == -EDQUOT && s.requests == 10);
    assert(issue(CARD, LOGICAL) == 40);
    begin();
    for (int i = 0; i < 20; ++i)
        exchange(NETWORK, SIGNAL, success, sizeof(success));
    ready_for(5, 2);
    assert(lower() == -EDQUOT && !s.low_attempted && s.requests == 27);
}

int main(void)
{
    fixed_queries();
    transitions();
    registration_checks();
    incomplete_or_mixed();
    restricted();
    spent();
    bounds();
    puts("PASS power gates, one-shot transitions, current NAS evidence and 27/10 quotas");
    return 0;
}
