// SPDX-License-Identifier: GPL-2.0-only
/* One K40 X55M, one RAM boot, standard QRTR messages over channels 20/21.
 * Keep this link separate from the AP's QRTR clients (including WLAN).
 */
#include <linux/capability.h>
#include <linux/device.h>
#include <linux/hex.h>
#include <linux/mhi.h>
#include <linux/module.h>
#include <linux/qrtr.h>
#include <linux/slab.h>
#include <linux/unaligned.h>

#include "ipcr-wire.h"

#define RADIO_RX 16384
#define RADIO_DEPTH 63

static DEFINE_SPINLOCK(radio_lock);
static struct ipcr_session radio_state;
static struct mhi_device *handset;
static atomic_t claimed = ATOMIC_INIT(0);
static atomic_t fault = ATOMIC_INIT(0);
static bool live;

/* Reset completions can run under the MHI PM lock, even before remove().
 * Do not take radio_lock, inspect an uninitialised dir or requeue on error.
 */
static void stop_link(int rc)
{
	atomic_cmpxchg(&fault, 0, rc < 0 ? rc : -EIO);
}

/* Called with radio_lock held. All uplinks, including HELLO and RESUME_TX,
 * must share one producer. MHI owns the copy up to the UL completion.
 */
static int transmit(struct mhi_device *mdev, const u8 *wire, int len)
{
	u8 *copy;
	int ret;

	if (atomic_read(&fault) || len < 1 || len > TX_MAX)
		return -EIO;
	copy = kmemdup(wire, len, GFP_ATOMIC);
	if (!copy)
		return -ENOMEM;
	ret = mhi_queue_buf(mdev, DMA_TO_DEVICE, copy, len, MHI_EOT);
	if (ret)
		kfree(copy);
	return ret;
}

static void radio_ul(struct mhi_device *mdev, struct mhi_result *r)
{
	if (r->transaction_status)
		stop_link(r->transaction_status);
	kfree(r->buf_addr);
}

static void radio_dl(struct mhi_device *mdev, struct mhi_result *r)
{
	unsigned long flags;
	u8 wire[TX_MAX];
	int rc;

	if (r->transaction_status || r->bytes_xferd > RADIO_RX) {
		stop_link(r->transaction_status);
		return;
	}
	spin_lock_irqsave(&radio_lock, flags);
	if (handset != mdev || atomic_read(&fault))
		goto done;
	rc = ipcr_receive(&radio_state, r->buf_addr, r->bytes_xferd, wire);
	memzero_explicit(r->buf_addr, r->bytes_xferd);
	if (rc > 0)
		rc = transmit(mdev, wire, rc);
	if (!rc && !atomic_read(&fault))
		rc = mhi_queue_buf(mdev, DMA_FROM_DEVICE, r->buf_addr, RADIO_RX, MHI_EOT);
	if (rc)
		stop_link(rc);
done:
	spin_unlock_irqrestore(&radio_lock, flags);
}

static ssize_t link_status_show(struct device_driver *drv, char *buf)
{
	const struct ipcr_session *s = &radio_state;
	u32 i, services = 0, node, ports[SERVICES];
	unsigned long flags;
	int result, err;

	spin_lock_irqsave(&radio_lock, flags);
	err = atomic_read(&fault);
	if (err) {
		result = sysfs_emit(buf, "failed %d\n", err);
	} else if (!live) {
		result = sysfs_emit(buf, "idle\n");
	} else {
		for (i = 0; i < s->count; i++)
			services |= BIT(s->routes[i].service);
		result = sysfs_emit(buf,
			"hello=%u announcements=%u services=%u target=%d sent=%u answers=%u ignored=%u\n",
			s->hellos, s->announcements, services, ipcr_choose(s, &node, ports),
			s->requests, s->responses, s->ignored);
	}
	spin_unlock_irqrestore(&radio_lock, flags);
	return result;
}

static ssize_t query_show(struct device_driver *drv, char *buf)
{
	unsigned long flags;
	ssize_t len;
	bool permitted = capable(CAP_SYS_ADMIN);

	spin_lock_irqsave(&radio_lock, flags);
	if (!live || atomic_read(&fault))
		len = -ENODEV;
	else if (!permitted)
		len = -EPERM;
	else if (!radio_state.length)
		len = -EAGAIN;
	else {
		BUILD_BUG_ON(2 * REPLY_MAX + 1 >= PAGE_SIZE);
		bin2hex(buf, radio_state.reply, radio_state.length);
		len = 2 * radio_state.length;
		buf[len++] = '\n';
	}
	spin_unlock_irqrestore(&radio_lock, flags);
	return len;
}

/* Hex encoding of a service number and a seven-byte empty QMI request.
 * "drop" just discards the local wait and reply, including on timeout.
 * It never cancels a transaction over the air or restores the scan budget.
 */
static ssize_t query_store(struct device_driver *drv, const char *buf, size_t n)
{
	u8 q[8], wire[TX_MAX];
	bool drop = n == 5 && !memcmp(buf, "drop\n", 5);
	struct mhi_device *mdev;
	struct device *dev;
	unsigned long flags;
	int rc;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;
	if (!drop && (n != 17 || buf[16] != '\n' || hex2bin(q, buf, sizeof(q))))
		return -EINVAL;
	spin_lock_irqsave(&radio_lock, flags);
	mdev = handset;
	dev = live && mdev ? get_device(&mdev->dev) : NULL;
	spin_unlock_irqrestore(&radio_lock, flags);
	if (!dev)
		return -ENODEV;
	/* Exclude unbind and channel reset. Recheck at the point of use. */
	if (!device_trylock(dev)) {
		put_device(dev);
		return -EBUSY;
	}
	spin_lock_irqsave(&radio_lock, flags);
	if (!live || handset != mdev || atomic_read(&fault)) {
		rc = -ENODEV;
	} else if (drop) {
		ipcr_clear(&radio_state);
		rc = 0;
	} else {
		rc = ipcr_request(&radio_state, q, wire);
		if (rc > 0) {
			rc = transmit(mdev, wire, rc);
			if (rc)
				stop_link(rc);
		}
	}
	spin_unlock_irqrestore(&radio_lock, flags);
	device_unlock(dev);
	put_device(dev);
	return rc ? rc : (ssize_t)n;
}

static struct driver_attribute driver_attr_link_status =
	__ATTR(link_status, 0400, link_status_show, NULL);
static struct driver_attribute driver_attr_query =
	__ATTR(query, 0600, query_show, query_store);
static struct attribute *radio_attrs[] = {
	&driver_attr_link_status.attr, &driver_attr_query.attr, NULL
};
ATTRIBUTE_GROUPS(radio);

static int radio_probe(struct mhi_device *mdev, const struct mhi_device_id *id)
{
	u8 wire[TX_MAX];
	void *rx[RADIO_DEPTH];
	unsigned long flags;
	int i, depth, rc;

	if (!mdev->mhi_cntrl->name || strcmp(mdev->mhi_cntrl->name, "qcom-sdx55m-alioth") ||
	    strcmp(dev_name(mdev->mhi_cntrl->cntrl_dev), "0002:01:00.0") ||
	    !mdev->name || strcmp(mdev->name, "X55_IPCR") ||
	    mdev->ul_chan_id != 20 || mdev->dl_chan_id != 21 ||
	    atomic_cmpxchg(&claimed, 0, 1))
		return -ENODEV;
	rc = mhi_prepare_for_transfer(mdev);
	if (rc)
		goto failed;
	depth = mhi_get_free_desc_count(mdev, DMA_FROM_DEVICE);
	if (depth < 1 || depth > RADIO_DEPTH) {
		rc = -ERANGE;
		goto failed;
	}
	for (i = 0; i < depth; i++) {
		rx[i] = devm_kzalloc(&mdev->dev, RADIO_RX, GFP_KERNEL);
		if (!rx[i]) {
			rc = -ENOMEM;
			goto failed;
		}
	}
	spin_lock_irqsave(&radio_lock, flags);
	handset = mdev;
	for (i = 0; i < depth; i++) {
		rc = mhi_queue_buf(mdev, DMA_FROM_DEVICE, rx[i], RADIO_RX, MHI_EOT);
		if (rc)
			break;
	}
	if (!rc)
		rc = transmit(mdev, wire, ipcr_hello(wire, QRTR_NODE_BCAST));
	if (!rc && !atomic_read(&fault))
		live = true;
	else {
		handset = NULL;
		rc = rc ?: -EIO;
	}
	spin_unlock_irqrestore(&radio_lock, flags);
	if (!rc)
		return 0;
failed:
	/* The 7.2 MHI core unprepares on probe failure, before devres release. */
	stop_link(rc);
	return rc;
}

static void radio_remove(struct mhi_device *mdev)
{
	unsigned long flags;

	stop_link(-ENOTCONN);
	spin_lock_irqsave(&radio_lock, flags);
	live = false;
	handset = NULL;
	memzero_explicit(&radio_state, sizeof(radio_state));
	spin_unlock_irqrestore(&radio_lock, flags);
}

static const struct mhi_device_id radio_channels[] = {
	{ .chan = "X55_IPCR" }, {}
};

static struct mhi_driver radio_driver = {
	.id_table = radio_channels,
	.probe = radio_probe,
	.remove = radio_remove,
	.dl_xfer_cb = radio_dl,
	.ul_xfer_cb = radio_ul,
	.driver.name = "alioth_ipcr",
	.driver.groups = radio_groups,
};
module_mhi_driver(radio_driver);

MODULE_DESCRIPTION("K40 isolated SIM status and no-SIM signal trial");
MODULE_LICENSE("GPL");
