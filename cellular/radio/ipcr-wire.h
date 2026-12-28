/* SPDX-License-Identifier: GPL-2.0-only */
/* Point-to-point QRTR for the K40's one temporary IPCR link. No shared
 * name service, forwarding, bindable socket or user-supplied destination.
 * Wire formats follow net/qrtr/{af_qrtr,ns}.c and uapi/linux/qrtr.h.
 */
#ifndef ALIOTH_IPCR_WIRE_H
#define ALIOTH_IPCR_WIRE_H

#define HOST_NODE 1
#define LOCAL_PORT 0x4000
#define TX_MAX 52
#define REPLY_MAX 2047
#define MAX_ROUTES 24

enum service_index { UIM, DMS, NAS, SERVICES };

struct ipcr_frame {
	u32 kind, node, port, to, dest, size;
	bool confirm;
	const u8 *body;
};

struct ipcr_route {
	u32 node, port, instance, service;
};

struct ipcr_session {
	struct ipcr_route routes[MAX_ROUTES];
	u32 count, node, ports[SERVICES], pending[SERVICES];
	u32 hellos, announcements, requests, responses, ignored;
	bool selected, active, empty, online, scanned;
	u16 txn, message;
	u32 index, length;
	u8 reply[REPLY_MAX];
};

static bool ipcr_header(struct ipcr_frame *p, const u8 *data, u32 len)
{
	u32 head;

	if (len < 16 || len > 65535 || (len & 3))
		return false;
	if (get_unaligned_le32(data) == 1) {
		if (len < 32)
			return false;
		head = 32;
		p->kind = get_unaligned_le32(data + 4);
		p->node = get_unaligned_le32(data + 8);
		p->port = get_unaligned_le32(data + 12);
		p->confirm = !!get_unaligned_le32(data + 16);
		p->size = get_unaligned_le32(data + 20);
		p->to = get_unaligned_le32(data + 24);
		p->dest = get_unaligned_le32(data + 28);
	} else if (data[0] == 3) {
		head = 16 + data[3];
		p->kind = data[1];
		p->confirm = !!(data[2] & 1);
		p->size = get_unaligned_le32(data + 4);
		p->node = get_unaligned_le16(data + 8);
		p->port = get_unaligned_le16(data + 10);
		p->to = get_unaligned_le16(data + 12);
		p->dest = get_unaligned_le16(data + 14);
		if (p->port == 0xfffe)
			p->port = QRTR_PORT_CTRL;
		if (p->dest == 0xfffe)
			p->dest = QRTR_PORT_CTRL;
	} else {
		return false;
	}
	if (!p->size || p->size > len || head + ALIGN(p->size, 4) != len)
		return false;
	if (p->port == 0xffff || p->port == 0xfffe)
		p->port = QRTR_PORT_CTRL;
	if (p->dest == 0xffff || p->dest == 0xfffe)
		p->dest = QRTR_PORT_CTRL;
	p->body = data + head;
	return true;
}

static int ipcr_packet(u8 *out, u32 kind, u32 from, u32 node, u32 port,
		       bool confirm, u32 size)
{
	memset(out, 0, TX_MAX);
	put_unaligned_le32(1, out);
	put_unaligned_le32(kind, out + 4);
	put_unaligned_le32(HOST_NODE, out + 8);
	put_unaligned_le32(from, out + 12);
	put_unaligned_le32(confirm, out + 16);
	put_unaligned_le32(size, out + 20);
	put_unaligned_le32(node, out + 24);
	put_unaligned_le32(port, out + 28);
	return 32 + ALIGN(size, 4);
}

static int ipcr_hello(u8 *out, u32 node)
{
	int len = ipcr_packet(out, QRTR_TYPE_HELLO, QRTR_PORT_CTRL, node,
			      QRTR_PORT_CTRL, false, 20);

	put_unaligned_le32(QRTR_TYPE_HELLO, out + 32);
	return len;
}

static int ipcr_index(u32 service)
{
	switch (service) {
	case 11: return UIM;
	case 2: return DMS;
	case 3: return NAS;
	default: return -1;
	}
}

/* A single remote node must provide all three services. Ignore aliases
 * for the same port. Do not guess between competing primary instances.
 */
static int ipcr_choose(const struct ipcr_session *s, u32 *node, u32 *ports)
{
	unsigned int i, j, found = 0;

	for (i = 0; i < s->count; i++) {
		const struct ipcr_route *a = &s->routes[i];
		u32 best[SERVICES] = { ~0U, ~0U, ~0U };
		u32 next[SERVICES] = {};
		bool conflict[SERVICES] = {};

		if (a->service != UIM)
			continue;
		for (j = 0; j < s->count; j++) {
			const struct ipcr_route *b = &s->routes[j];
			u32 k = b->service;

			if (b->node != a->node)
				continue;
			if (b->instance < best[k]) {
				best[k] = b->instance;
				next[k] = b->port;
				conflict[k] = false;
			} else if (b->instance == best[k] && next[k] != b->port) {
				conflict[k] = true;
			}
		}
		if (!next[UIM] || !next[DMS] || !next[NAS])
			continue;
		if (conflict[UIM] || conflict[DMS] || conflict[NAS] ||
		    next[UIM] == next[DMS] || next[UIM] == next[NAS] ||
		    next[DMS] == next[NAS] || (found && *node != a->node))
			return -EADDRNOTAVAIL;
		*node = a->node;
		memcpy(ports, next, sizeof(next));
		found = 1;
	}
	return found;
}

static int ipcr_server(struct ipcr_session *s, const struct ipcr_frame *p)
{
	const u8 *b = p->body;
	u32 ports[SERVICES], node, port, inst, i;
	int k;

	if (p->size < 20)
		return -EPROTO;
	k = ipcr_index(get_unaligned_le32(b + 4));
	inst = get_unaligned_le32(b + 8) >> 8;
	node = get_unaligned_le32(b + 12);
	port = get_unaligned_le32(b + 16);
	if (!port || port >= QRTR_PORT_CTRL || port == 0xfffe || port == 0xffff ||
	    node == HOST_NODE || node == QRTR_NODE_BCAST)
		return 0;
	for (i = 0; i < s->count; i++) {
		struct ipcr_route *old = &s->routes[i];

		if (old->node != node || old->port != port)
			continue;
		if (k < 0 || old->service != (u32)k || old->instance != inst)
			return -ESTALE;
		if (p->kind == QRTR_TYPE_NEW_SERVER)
			return 0;
		s->routes[i] = s->routes[--s->count];
		break;
	}
	if (k < 0)
		return 0;
	if (p->kind == QRTR_TYPE_NEW_SERVER) {
		if (s->count == MAX_ROUTES)
			return -ENOSPC;
		s->routes[s->count++] = (struct ipcr_route){ node, port, inst, k };
	}
	if (s->selected && (ipcr_choose(s, &node, ports) != 1 ||
			    node != s->node || memcmp(ports, s->ports, sizeof(ports))))
		return -ESTALE;
	return 0;
}

/* Check the two scan prerequisites again in the driver. The UIM service
 * reports a variable-length app list for a present card. We only accept a
 * nonempty array in which every entry is absent and has zero applications.
 */
static bool ipcr_prereq(const u8 *b, u32 n, bool card)
{
	u32 pos, off = 7, count = 0, valid = 0;
	bool ok = false, seen = false;

	while (off < n) {
		u32 len, tag;

		if (n - off < 3)
			return false;
		tag = b[off];
		len = get_unaligned_le16(b + off + 1);
		off += 3;
		if (len > n - off)
			return false;
		if (tag == 2) {
			if (ok || len != 4 || get_unaligned_le32(b + off))
				return false;
			ok = true;
		} else if (card && tag == 0x10) {
			if (seen || len < 15 || len > 21 || len != 9 + 6U * b[off + 8])
				return false;
			count = b[off + 8];
			for (pos = 9; pos < len; pos += 6)
				if (b[off + pos] || b[off + pos + 5])
					return false;
			seen = true;
		} else if (card && tag == 0x12) {
			if (valid || len < 2 || len > 3 || b[off] + 1U != len)
				return false;
			valid = b[off];
			for (pos = 1; pos < len; pos++)
				if (b[off + pos] != 1)
					return false;
		} else if (!card && tag == 1) {
			if (seen || len != 1 || b[off])
				return false;
			seen = true;
		}
		off += len;
	}
	return ok && seen && (!valid || count == valid);
}

static void ipcr_clear(struct ipcr_session *s)
{
	s->active = false;
	s->length = 0;
	memzero_explicit(s->reply, sizeof(s->reply));
}

/* Only six fixed zero-TLV queries. No raw transmit or service selection. */
static int ipcr_request(struct ipcr_session *s, const u8 *q, u8 *out)
{
	int k = ipcr_index(q[0]), len;
	u16 txn = get_unaligned_le16(q + 2), msg = get_unaligned_le16(q + 4);

	if (q[1] || q[6] || q[7] || !txn || txn <= s->txn ||
	    !((k == UIM && msg == 0x2f) || (k == DMS && msg == 0x2d) ||
	      (k == NAS && (msg == 0x20 || msg == 0x21 || msg == 0x24 || msg == 0x4f))))
		return -EINVAL;
	if (s->active)
		return -EBUSY;
	if (!s->selected) {
		if (ipcr_choose(s, &s->node, s->ports) != 1)
			return -EAGAIN;
		s->selected = true;
	}
	if (s->requests >= 24 || s->pending[k] >= 10)
		return -EDQUOT;
	if (msg == 0x21) {
		if (!s->empty || !s->online || s->scanned)
			return -EPERM;
		s->scanned = true;
	}
	if (k == UIM)
		s->empty = false;
	if (k == DMS)
		s->online = false;
	ipcr_clear(s);
	s->active = true;
	s->requests++;
	s->index = k;
	s->txn = txn;
	s->message = msg;
	len = ipcr_packet(out, QRTR_TYPE_DATA, LOCAL_PORT + k, s->node,
			  s->ports[k], ++s->pending[k] == 5, 7);
	memcpy(out + 32, q + 1, 7);
	return len;
}

/* A return value above zero is the size of a required protocol response. */
static int ipcr_receive(struct ipcr_session *s, const u8 *data, u32 len, u8 *out)
{
	struct ipcr_frame p;
	const u8 *b;
	u32 k;

	if (!ipcr_header(&p, data, len)) {
		s->ignored++;
		return 0;
	}
	b = p.body;
	if (p.dest == QRTR_PORT_CTRL && p.port == QRTR_PORT_CTRL &&
	    p.node != HOST_NODE && p.node != QRTR_NODE_BCAST &&
	    p.size >= 4 && get_unaligned_le32(b) == p.kind) {
		switch (p.kind) {
		case QRTR_TYPE_HELLO:
			/* Flashless SDX55M may ignore an early host HELLO. Reply
			 * once to its first HELLO. Never start a HELLO loop.
			 */
			if (!s->hellos++)
				return ipcr_hello(out, p.node);
			return 0;
		case QRTR_TYPE_NEW_SERVER:
			s->announcements++;
			fallthrough;
		case QRTR_TYPE_DEL_SERVER:
			return ipcr_server(s, &p);
		case QRTR_TYPE_EXIT:
		case QRTR_TYPE_BYE:
			return -ENOTCONN;
		}
	}
	if (!s->selected || p.node != s->node || p.to != HOST_NODE)
		goto ignore;
	if (p.kind == QRTR_TYPE_RESUME_TX && p.size >= 20 &&
	    get_unaligned_le32(b) == QRTR_TYPE_RESUME_TX &&
	    get_unaligned_le32(b + 4) == s->node) {
		for (k = 0; k < SERVICES; k++)
			if (get_unaligned_le32(b + 8) == s->ports[k])
				s->pending[k] = 0;
		return 0;
	}
	if (p.kind != QRTR_TYPE_DATA || p.dest < LOCAL_PORT || p.dest >= LOCAL_PORT + SERVICES)
		goto ignore;
	k = p.dest - LOCAL_PORT;
	if (p.port != s->ports[k])
		goto ignore;
	if (s->active && k == s->index && p.size >= 7 && b[0] == 2 &&
	    get_unaligned_le16(b + 1) == s->txn && get_unaligned_le16(b + 3) == s->message) {
		if (get_unaligned_le16(b + 5) != p.size - 7 || p.size > sizeof(s->reply))
			return -EMSGSIZE;
		if (k == UIM)
			s->empty = ipcr_prereq(b, p.size, true);
		if (k == DMS)
			s->online = ipcr_prereq(b, p.size, false);
		memcpy(s->reply, b, p.size);
		s->length = p.size;
		s->responses++;
		s->active = false;
	} else {
		s->ignored++;
	}
	if (p.confirm) {
		len = ipcr_packet(out, QRTR_TYPE_RESUME_TX, p.dest, p.node, p.port, false, 20);
		put_unaligned_le32(QRTR_TYPE_RESUME_TX, out + 32);
		put_unaligned_le32(HOST_NODE, out + 36);
		put_unaligned_le32(p.dest, out + 40);
		return len;
	}
	return 0;
ignore:
	s->ignored++;
	return 0;
}
#endif
