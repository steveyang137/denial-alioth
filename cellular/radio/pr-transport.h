/* SPDX-License-Identifier: GPL-2.0-only */
/* Private AP file service for the modem on this MHI link. Userspace can
 * reply to a live TFTP request but cannot address another QRTR endpoint.
 * A token names one volatile session. It conveys no address or pathname.
 */
#define PR_PORT 0x5000U
#define PR_MAX 8
#define PR_QUEUE 64
#define PR_RX 1024
#define PR_TX 8196
#define PR_PIECE 2000

struct pr_peer {
	u32 node, port, local, unconfirmed;
	bool denied;
};

struct pr_message {
	u32 local, len;
	u8 payload[PR_RX + 1];
};

struct pr_router {
	struct pr_peer peers[PR_MAX];
	struct pr_message queue[PR_QUEUE];
	u32 head, tail, serial, packets, total, notices;
	u32 token, buffered;
	u8 block[PR_TX];
};

static struct pr_router files;

static int pr_advertise(struct mhi_device *mdev, u32 node)
{
	u8 out[TX_MAX];
	int len;

	if (files.notices >= 4)
		return 0;
	files.notices++;
	len = ipcr_packet(out, QRTR_TYPE_NEW_SERVER, QRTR_PORT_CTRL,
			  node, QRTR_PORT_CTRL, false, 20);
	put_unaligned_le32(QRTR_TYPE_NEW_SERVER, out + 32);
	put_unaligned_le32(4096, out + 36);
	put_unaligned_le32(0x301, out + 40); /* version 1, instance 3 */
	put_unaligned_le32(HOST_NODE, out + 44);
	put_unaligned_le32(PR_PORT, out + 48);
	return transmit(mdev, out, len);
}

static int pr_ack(struct mhi_device *mdev, const struct ipcr_frame *p)
{
	u8 wire[TX_MAX];
	int len;

	if (!p->confirm)
		return 0;
	len = ipcr_packet(wire, QRTR_TYPE_RESUME_TX, p->dest, p->node, p->port, false, 20);
	put_unaligned_le32(QRTR_TYPE_RESUME_TX, wire + 32);
	put_unaligned_le32(HOST_NODE, wire + 36);
	put_unaligned_le32(p->dest, wire + 40);
	return transmit(mdev, wire, len);
}

static bool pr_resume(const struct ipcr_frame *p)
{
	u32 i;

	if (p->kind != QRTR_TYPE_RESUME_TX || p->size < 20 ||
	    get_unaligned_le32(p->body) != QRTR_TYPE_RESUME_TX)
		return false;
	for (i = 0; i < PR_MAX; i++) {
		struct pr_peer *peer = &files.peers[i];

		if (peer->local && p->to == HOST_NODE && p->dest == peer->local &&
		    p->node == peer->node && p->port == peer->port &&
		    peer->node == get_unaligned_le32(p->body + 4) &&
		    peer->port == get_unaligned_le32(p->body + 8)) {
			peer->unconfirmed = 0;
			return true;
		}
	}
	return false;
}

static int pr_queue(struct mhi_device *mdev, const struct ipcr_frame *p)
{
	struct pr_message *msg;
	struct pr_peer *peer;
	int i, which = -1, available = -1;

	if (!files.notices || p->size < 2 || p->size > PR_RX ||
	    p->node == HOST_NODE || p->node == QRTR_NODE_BCAST ||
	    !p->port || p->port >= QRTR_PORT_CTRL || p->body[0])
		return 0;
	for (i = 0; i < PR_MAX; i++) {
		peer = &files.peers[i];
		if (!peer->local && available < 0)
			available = i;
		if (peer->local && peer->node == p->node && peer->port == p->port)
			which = i;
	}
	if (p->dest == PR_PORT) {
		if (p->body[1] != 1 && p->body[1] != 2)
			return 0;
		if (which < 0) {
			if (available < 0 || files.serial >= 8192)
				return -ENOSPC;
			which = available;
			peer = &files.peers[which];
			peer->node = p->node;
			peer->port = p->port;
			peer->local = PR_PORT + ++files.serial;
		}
		if (p->body[1] == 2)
			files.peers[which].denied = true;
	} else if (which < 0 || files.peers[which].local != p->dest ||
		   (p->body[1] != 4 && p->body[1] != 5)) {
		return 0;
	}
	if (files.tail - files.head >= PR_QUEUE)
		return -ENOSPC;
	msg = &files.queue[files.tail++ % PR_QUEUE];
	msg->local = files.peers[which].local;
	msg->len = p->size + 1;
	msg->payload[0] = which + 1;
	memcpy(msg->payload + 1, p->body, p->size);
	return pr_ack(mdev, p);
}

static int pr_route(struct mhi_device *mdev, const u8 *buf, u32 size)
{
	struct ipcr_frame p;
	u32 hellos = radio_state.hellos;
	u8 wire[TX_MAX];
	int rc;

	if (!ipcr_header(&p, buf, size)) {
		radio_state.ignored++;
		return 0;
	}
	if (pr_resume(&p))
		return 0;
	if (p.kind == QRTR_TYPE_DATA && p.to == HOST_NODE &&
	    p.dest >= PR_PORT && p.dest <= PR_PORT + 8192)
		return pr_queue(mdev, &p);
	rc = ipcr_receive(&radio_state, buf, size, wire);
	if (rc > 0)
		rc = transmit(mdev, wire, rc);
	if (!rc && radio_state.hellos != hellos)
		rc = pr_advertise(mdev, p.node);
	return rc;
}

static ssize_t configuration_show(struct device_driver *drv, char *buf)
{
	unsigned long flags;
	int len = -EAGAIN;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;
	spin_lock_irqsave(&radio_lock, flags);
	if (atomic_read(&fault))
		len = -ENODEV;
	else while (files.head != files.tail) {
		struct pr_message *msg = &files.queue[files.head++ % PR_QUEUE];

		/* A released token may since have been assigned a new port. */
		if (files.peers[msg->payload[0] - 1].local == msg->local) {
			bin2hex(buf, msg->payload, msg->len);
			len = 2 * msg->len;
			buf[len++] = '\n';
		}
		memzero_explicit(msg, sizeof(*msg));
		if (len > 0)
			break;
	}
	spin_unlock_irqrestore(&radio_lock, flags);
	return len;
}

/* The sysfs control file is page sized. One write submits a fragment:
 * token, flags, little-endian offset, payload, encoded as hex and LF.
 * 0 releases the session, 1 continues, 2 finishes one TFTP datagram.
 * Never send a partial datagram. Only DATA, ERROR and OACK are possible.
 */
static int pr_submit(struct mhi_device *mdev, u8 *q, u32 n)
{
	struct pr_peer *peer;
	u32 id, offset, size, bytes;
	u8 *wire, op;
	int rc;

	if (n < 4 || n > PR_PIECE + 4)
		return -EINVAL;
	id = q[0];
	offset = get_unaligned_le16(q + 2);
	if (!id || id > PR_MAX || q[1] > 2)
		return -EINVAL;
	peer = &files.peers[id - 1];
	if (!peer->local)
		return -ESTALE;
	if (!q[1]) {
		if (n != 4 || offset || files.buffered)
			return -EINVAL;
		memset(peer, 0, sizeof(*peer));
		return 0;
	}
	if (offset != files.buffered || (offset && files.token != id) ||
	    n == 4 || n - 4 > PR_TX - offset)
		return -EINVAL;
	size = offset + n - 4;
	memcpy(files.block + offset, q + 4, n - 4);
	if (q[1] == 1) {
		files.token = id;
		files.buffered = size;
		return 0;
	}
	op = files.block[1];
	if (size < 4 || files.block[0] || (op != 3 && op != 5 && op != 6) ||
	    (peer->denied && op != 5) || (op != 3 && size > 256))
		return -EPERM;
	if (files.packets >= 100000 || files.total + size > 128U * 1024 * 1024)
		return -EDQUOT;
	if (peer->unconfirmed >= 10)
		return -EAGAIN;
	/* Allocate one DMA buffer, including zero padding. ipcr_packet()
	 * initializes TX_MAX bytes even for short protocol responses.
	 */
	bytes = 32 + ALIGN(size, 4);
	wire = kzalloc(bytes < TX_MAX ? TX_MAX : bytes, GFP_ATOMIC);
	if (!wire)
		return -ENOMEM;
	ipcr_packet(wire, QRTR_TYPE_DATA, peer->local, peer->node, peer->port,
		    peer->unconfirmed == 4, size);
	memcpy(wire + 32, files.block, size);
	rc = mhi_queue_buf(mdev, DMA_TO_DEVICE, wire, bytes, MHI_EOT);
	if (rc) {
		kfree(wire);
		return rc;
	}
	peer->unconfirmed++;
	files.packets++;
	files.total += size;
	files.buffered = 0;
	files.token = 0;
	memzero_explicit(files.block, size);
	return 0;
}

static ssize_t configuration_store(struct device_driver *drv, const char *buf, size_t n)
{
	struct mhi_device *mdev;
	struct device *dev;
	unsigned long flags;
	u8 *q;
	int rc = -EINVAL;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;
	if (n < 9 || n > 2 * (PR_PIECE + 4) + 1 || !(n & 1) || buf[n - 1] != '\n')
		return -EINVAL;
	q = kmalloc(n / 2, GFP_KERNEL);
	if (!q)
		return -ENOMEM;
	if (hex2bin(q, buf, n / 2))
		goto done;
	spin_lock_irqsave(&radio_lock, flags);
	mdev = handset;
	dev = live && mdev ? get_device(&mdev->dev) : NULL;
	spin_unlock_irqrestore(&radio_lock, flags);
	if (!dev) {
		rc = -ENODEV;
		goto done;
	}
	if (!device_trylock(dev)) {
		rc = -EBUSY;
		goto put;
	}
	spin_lock_irqsave(&radio_lock, flags);
	if (!live || handset != mdev || atomic_read(&fault)) {
		rc = -ENODEV;
	} else {
		rc = pr_submit(mdev, q, n / 2);
		if (rc && rc != -EAGAIN)
			stop_link(rc);
	}
	spin_unlock_irqrestore(&radio_lock, flags);
	device_unlock(dev);
put:
	put_device(dev);
done:
	kfree(q);
	return rc ? rc : (ssize_t)n;
}
