/* SPDX-License-Identifier: GPL-2.0-only */
/* Extra predicates for the separate K40 configuration trial. A service
 * error, invalid UIM flag, missing physical slot or restriction is not
 * permission to request normal operation or network discovery.
 */
static bool pr_can_request(const struct ipcr_session *s)
{
	return !s->stage && s->empty && s->physical && s->clear && s->samples >= 2 && !s->blocked;
}

static void pr_before(struct ipcr_session *s, u32 k, u16 msg)
{
	if (k == UIM) {
		if (msg == 0x2f) {
			s->clear = s->online = false;
			s->empty = false;
			s->physical = false;
			s->stage = 1;
		} else {
			s->physical = false;
			s->stage = s->stage == 2 ? 3 : 0;
		}
	}
	if (k == DMS) {
		s->online = false;
		s->clear = false;
		if (msg == 0x2e) {
			s->attempted = true;
			s->samples = 0;
			s->stage = 0;
		} else {
			s->stage = s->stage == 4 ? 5 : 0;
		}
	}
}

static bool pr_physical(const u8 *value, u32 n)
{
	int i;

	if (n != 21 || value[0] != 2)
		return false;
	for (i = 1; i < 21; i += 10) {
		/* Only an explicit absent slot without an attached card ID. */
		if (get_unaligned_le32(value + i) != 1 ||
		    get_unaligned_le32(value + i + 4) > 1 || value[i + 9])
			return false;
	}
	return true;
}

static void pr_after(struct ipcr_session *s, const u8 *b, u32 n)
{
	u32 offset = 7, seen = 0, mode = ~0U;
	bool success = false, value = false;

	if (s->index == NAS)
		return;
	while (offset < n) {
		u32 tag, len;
		const u8 *v;

		if (n - offset < 3)
			goto bad;
		tag = b[offset];
		len = get_unaligned_le16(b + offset + 1);
		offset += 3;
		if (len > n - offset)
			goto bad;
		v = b + offset;
		if (tag < 32) {
			if (seen & (1U << tag))
				goto bad;
			seen |= 1U << tag;
		}
		if (tag == 2) {
			success = len == 4 && !get_unaligned_le32(v);
		} else if (s->index == UIM && tag == 0x10) {
			if (s->message == 0x47)
				value = pr_physical(v, len);
			else
				value = len == 21 && ipcr_prereq(b, n, true);
		} else if (s->index == DMS && s->message == 0x2d) {
			if (tag == 1 && len == 1)
				mode = *v;
			if ((tag == 0x10 && (len != 2 || get_unaligned_le16(v))) ||
			    (tag == 0x11 && (len != 1 || *v)))
				s->blocked = true;
		}
		offset += len;
	}
	if (!success)
		goto bad;
	if (s->index == UIM) {
		if (!value)
			goto bad;
		if (s->message == 0x2f && s->stage == 1) {
			s->empty = true;
			s->stage = 2;
		} else if (s->message == 0x47 && s->stage == 3) {
			s->physical = true;
			s->stage = 4;
		} else {
			goto bad;
		}
	} else if (s->message == 0x2d) {
		s->clear = !s->blocked && (mode == 0 || mode == 1 || mode == 3);
		s->online = mode == 0 && s->clear;
		if (s->stage == 5 && s->clear && s->empty && s->physical)
			s->samples++;
		else
			s->samples = 0;
		s->stage = 0;
	}
	return;
bad:
	s->stage = s->samples = 0;
	s->clear = false;
	s->online = false;
	if (s->message == 0x2e)
		s->blocked = true;
}

static bool pr_valid_query(int k, const u8 *q, u32 n, u16 msg)
{
	if (n == 12 && k == DMS && msg == 0x2e)
		return !memcmp(q + 6, "\004\000\001\001\000\000", 6);
	if (n != 8 || q[6] || q[7])
		return false;
	return (k == UIM && (msg == 0x2f || msg == 0x47)) ||
		(k == DMS && msg == 0x2d) ||
		(k == NAS && (msg == 0x20 || msg == 0x21 || msg == 0x24 || msg == 0x4f));
}
