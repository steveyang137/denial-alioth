// SPDX-License-Identifier: GPL-2.0-only
/* The original gate suite still runs against IID3. Reuse its QMI peer and
 * regression cases here, replacing the old blanket rejection of NO_ATR.
 */
#define main iid3_gate_suite
#include "test-pr-gates.c"
#undef main

static const u8 no_atr[] = {
    2, 4, 0, 0, 0, 0, 0,
    16, 21, 0, 255, 255, 255, 255, 255, 255, 255, 255, 2,
    2, 0, 0, 0, 3, 0,                     /* card error, NO_ATR, zero apps */
    2, 0, 0, 0, 3, 0,
    18, 3, 0, 2, 1, 1,                     /* both status entries valid */
};

static void logical_errors(void)
{
    exchange(CARD, LOGICAL, no_atr, sizeof(no_atr));
    assert(s.stage == 2 && !s.physical && !pr_can_request(&s));
    denied();
}

static void observed(u8 state)
{
    logical_errors();
    exchange(CARD, PHYSICAL, physical, sizeof(physical));
    denied();
    mode(state, 0, 0);
}

static void logical_combinations(void)
{
    for (unsigned errors = 0; errors < 4; ++errors) {
        u8 fields[sizeof(no_atr)];
        memcpy(fields, no_atr, sizeof(fields));
        for (int i = 0; i < 2; ++i)
            if (!(errors & (1U << i)))
                memset(fields + 19 + 6 * i, 0, 6);
        for (int present = 0; present < 2; ++present) {
            u16 n = present ? sizeof(fields) : sizeof(empty);
            begin();
            for (int group = 0; group < 2; ++group) {
                assert(issue(CARD, LOGICAL) == 40);
                reply(fields, n);
                assert(!memcmp(s.reply + 7, fields, n)); /* retain the original errors */
                ipcr_clear(&s);
                denied();
                exchange(CARD, PHYSICAL, physical, sizeof(physical));
                denied();
                mode(0, 0, 0);
                if (!group)
                    denied();
            }
            assert(s.samples == 2 && issue(NETWORK, SCAN) == 40);
            accept(success, sizeof(success));
            denied();
        }
    }
    puts("PASS both logical combinations per slot, optional validity and intact replies");
}

static void rejected_logical(void)
{
    u8 fields[sizeof(no_atr) + 14];
    for (int slot = 0; slot < 2; ++slot) {
        unsigned start = 19 + 6 * slot;
        const unsigned positions[] = {start, start + 4, start + 5, 35 + slot};
        for (unsigned i = 0; i < 4; ++i) {
            unsigned at = positions[i];
            for (int value = 0; value <= UINT8_MAX; ++value) {
                if (value == no_atr[at] || (!i && value == 0))
                    continue;
                memcpy(fields, no_atr, sizeof(no_atr));
                fields[at] = value;
                rejected_cards(LOGICAL, fields, sizeof(no_atr));
            }
        }
        memcpy(fields, no_atr, sizeof(no_atr));
        fields[start] = 0;
        fields[start + 5] = 1;
        rejected_cards(LOGICAL, fields, sizeof(no_atr));
    }
    /* A complete application entry also fails, even with a zero-length AID. */
    memcpy(fields, no_atr, sizeof(empty));
    fields[8] += 14;
    fields[30] = 1;
    memset(fields + sizeof(empty), 0, 14);
    memcpy(fields + sizeof(empty) + 14, valid, sizeof(valid));
    rejected_cards(LOGICAL, fields, sizeof(fields));
    for (unsigned n = 0; n < sizeof(no_atr); ++n)
        if (n != sizeof(empty))
            rejected_cards(LOGICAL, no_atr, n);
    memcpy(fields, no_atr, sizeof(no_atr));
    memcpy(fields + sizeof(no_atr), valid, sizeof(valid));
    rejected_cards(LOGICAL, fields, sizeof(no_atr) + sizeof(valid));
    fields[32] = 2;
    fields[34] = 1;
    rejected_cards(LOGICAL, fields, sizeof(no_atr) - 1);
    memcpy(fields, no_atr, sizeof(no_atr));
    fields[8] = 15;
    fields[18] = 1;
    rejected_cards(LOGICAL, fields, sizeof(empty) - 6);
    memcpy(fields, no_atr, sizeof(no_atr));
    memcpy(fields, error, sizeof(error));
    rejected_cards(LOGICAL, fields, sizeof(no_atr));
    puts("PASS per-slot state, reason, application count, validity, malformed and failed replies");
}

static void physical_failure(const u8 *fields, u16 length)
{
    begin();
    observed(3);
    logical_errors();
    exchange(CARD, PHYSICAL, fields, length);
    assert(!s.samples && !s.physical);
    mode(0, 0, 0);
    denied();
}

static void physical_required(void)
{
    begin();
    for (int i = 0; i < 2; ++i) {
        logical_errors();
        mode(0, 0, 0);
        denied();
    }
    u8 fields[sizeof(physical) + 1];
    for (int i = 11; i <= 21; i += 10) {
        const u32 states[] = {0, 2, 3, 257, UINT32_MAX};
        for (unsigned j = 0; j < sizeof(states) / sizeof(states[0]); ++j) {
            memcpy(fields, physical, sizeof(physical));
            put_unaligned_le32(states[j], fields + i);
            physical_failure(fields, sizeof(physical));
        }
        memcpy(fields, physical, sizeof(physical));
        put_unaligned_le32(2, fields + i + 4);
        physical_failure(fields, sizeof(physical));
        memcpy(fields, physical, sizeof(physical));
        fields[i + 9] = 1;
        physical_failure(fields, sizeof(physical));
        fields[8]++;
        memmove(fields + i + 11, fields + i + 10, sizeof(physical) - i - 10);
        fields[i + 10] = 0;
        physical_failure(fields, sizeof(fields));
    }
    memcpy(fields, physical, sizeof(physical));
    fields[8] = 11;
    fields[10] = 1;
    physical_failure(fields, sizeof(physical) - 10);
    physical_failure(error, sizeof(error));
    puts("PASS NO_ATR alone cannot authorize, both physical slots and zero ID lengths required");
}

static void restricted_modes(void)
{
    for (int state = 0; state <= UINT8_MAX; ++state) {
        if (state == 0 || state == 1 || state == 3)
            continue;
        begin();
        observed(3);
        observed(state);
        denied();
    }
    for (int i = 0; i <= 16; ++i) {
        begin();
        observed(3);
        logical_errors();
        exchange(CARD, PHYSICAL, physical, sizeof(physical));
        mode(3, i < 16 ? 1U << i : 0, i == 16);
        assert(s.blocked);
        observed(0);
        observed(0);
        denied();
    }
    puts("PASS NO_ATR cannot override a mode restriction or an unsupported mode");
}

static void fresh_after_enable(void)
{
    for (int i = 0; i < 3; ++i) {
        begin();
        observed(1);
        denied();
        observed(3);
        assert(issue(NETWORK, SCAN) == -EPERM);
        exchange(MODE, SET_ONLINE, success, sizeof(success));
        assert(s.attempted && !s.samples && !s.online);
        denied();
        observed(0);
        denied();
        observed(0);
        assert(pr_can_request(&s));
        if (i >= 1)
            logical_errors();
        if (i == 2)
            exchange(CARD, PHYSICAL, physical, sizeof(physical));
        const u8 *fields[] = {no_atr, physical, online};
        const u16 lengths[] = {sizeof(no_atr), sizeof(physical), sizeof(online)};
        const u16 messages[] = {LOGICAL, PHYSICAL, GET_MODE};
        assert(issue(i == 2 ? MODE : CARD, messages[i]) == 40);
        u32 n = answer(fields[i], lengths[i], false);
        u32 replies = s.responses;
        ipcr_clear(&s);                     /* timeout in any part revokes permission */
        assert(!s.stage && !s.samples && !s.clear);
        assert(!ipcr_receive(&s, rx, n, tx) && s.responses == replies);
        denied();
        observed(0);
        denied();
        observed(0);
        assert(issue(MODE, SET_ONLINE) == -EPERM);
        exchange(NETWORK, SCAN, success, sizeof(success));
        denied();
    }
    begin();
    observed(3);
    observed(3);
    exchange(MODE, SET_ONLINE, success, sizeof(success));
    observed(3);
    observed(3);
    denied();
    puts("PASS one enable, fresh observations, expired groups, late replies and one online scan");
}

static void quotas(void)
{
    begin();
    observed(0);
    observed(0);
    for (int i = 6; i < 24; ++i)
        exchange(NETWORK, 0x24, success, sizeof(success));
    assert(s.requests == 24 && pr_can_request(&s));
    assert(issue(NETWORK, SCAN) == -EDQUOT && !s.scanned);
    assert(issue(CARD, LOGICAL) == -EDQUOT && s.requests == 24);
    begin();
    for (int i = 0; i < 10; ++i) {
        assert(issue(CARD, LOGICAL) == 40);
        reply(no_atr, sizeof(no_atr));
        ipcr_clear(&s);
    }
    assert(issue(CARD, PHYSICAL) == -EDQUOT && s.requests == 10);
    puts("PASS 24 total transactions and 10 outstanding requests per service");
}

int main(void)
{
    fixed_messages();
    ordered_groups();
    logical_combinations();
    rejected_logical();
    physical_required();
    restricted_modes();
    dms_checks();
    online_and_scan();
    interrupted_group();
    interruption();
    fresh_after_enable();
    quotas();
    return 0;
}
