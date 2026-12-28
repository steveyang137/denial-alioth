// SPDX-License-Identifier: GPL-2.0-only
/*
 * Experimental flashless SDX55M transport for Xiaomi alioth.
 *
 * Protocol references: Qualcomm Sahara v9 and Dawid Wróbel's SDX55M RFC
 * (see docs/CELLULAR.zh-CN.md). One DMA buffer, one request at a time.
 * No debug interface, raw partitions, persistent EFS writes or crash dumps.
 */
#include <linux/device.h>
#include <linux/firmware.h>
#include <linux/mhi.h>
#include <linux/module.h>
#include <linux/pm_wakeup.h>
#include <linux/sizes.h>
#include <linux/unaligned.h>
#include <linux/workqueue.h>

#define SAHARA_MTU	0xffffU
#define SYNC_CHUNK	0xfff0U
#define SYNC_REGIONS	64

enum sahara_command {
	HELLO = 1, HELLO_RESP, READ_DATA, END_IMAGE, DONE, DONE_RESP,
	RESET, RESET_RESP, MEMORY_DEBUG, MEMORY_READ, CMD_READY, SWITCH_MODE,
	MEMORY_DEBUG64 = 0x10, MEMORY_READ64,
};

enum sahara_state { IDLE, COMMAND, IMAGE, SYNC, TABLE, PAYLOAD, WAIT_DONE, WAIT_RESET };

static const char * const images[] = {
	[6]  = "qcom/sdx55m/apps.mbn",
	[8]  = "qcom/sdx55m/qdsp6sw.mbn",
	[16] = "qcom/sdx55m/efs1.bin",
	[17] = "qcom/sdx55m/efs2.bin",
	[20] = "qcom/sdx55m/efs3.bin",
	[21] = "qcom/sdx55m/sbl1.mbn",
	[23] = "qcom/sdx55m/aop.mbn",
	[25] = "qcom/sdx55m/tz.mbn",
	[29] = "qcom/sdx55m/acdb.mbn",
	[33] = "qcom/sdx55m/hyp.mbn",
	[34] = "qcom/sdx55m/mdmddr.mbn",
	[36] = "qcom/sdx55m/multi_image_qti.mbn",
	[37] = "qcom/sdx55m/multi_image.mbn",
	[38] = "qcom/sdx55m/xbl_config.elf",
	[40] = "qcom/sdx55m/apdp.mbn",
	[41] = "qcom/sdx55m/devcfg.mbn",
	[42] = "qcom/sdx55m/sec.elf",
};

struct sync_region {
	u64 base;
	u64 size;
};

struct alioth_sahara {
	struct mhi_device *mdev;
	struct work_struct work;
	u8 *buf;
	bool sync;
	bool tx;
	int status;
	size_t count;
	enum sahara_state state;
	const struct firmware *fw;
	u32 image;
	size_t offset;
	u32 left;
	bool wide;
	u32 expected;
	u32 index;
	u32 regions;
	struct sync_region region[SYNC_REGIONS];
};

/* Positive results are TX lengths. Zero posts a fresh RX. Errors stop I/O. */
static int header(u8 *buf, u32 cmd, u32 len)
{
	memset(buf, 0, len);
	put_unaligned_le32(cmd, buf);
	put_unaligned_le32(len, buf + 4);
	return len;
}

static void put_image(struct alioth_sahara *s)
{
	release_firmware(s->fw);
	s->fw = NULL;
	s->left = 0;
}

static int image_chunk(struct alioth_sahara *s)
{
	u32 count = min(s->left, SAHARA_MTU);

	memcpy(s->buf, s->fw->data + s->offset, count);
	s->offset += count;
	s->left -= count;
	return count;
}

static int read_image(struct alioth_sahara *s)
{
	u32 id = get_unaligned_le32(s->buf + 8);
	u32 off = get_unaligned_le32(s->buf + 12);
	u32 len = get_unaligned_le32(s->buf + 16);

	if (!len || id >= ARRAY_SIZE(images) || !images[id] ||
	    (s->fw && s->image != id))
		return -EINVAL;

	if (!s->fw) {
		if (request_firmware_direct(&s->fw, images[id], &s->mdev->dev)) {
			/* End the Sahara exchange. Never fall back to a partition. */
			s->state = WAIT_RESET;
			return header(s->buf, RESET, 8);
		}
		s->image = id;
	}
	if (off >= s->fw->size || len > s->fw->size - off)
		return -ERANGE;
	s->offset = off;
	s->left = len;
	return image_chunk(s);
}

/* These are remote device addresses, never host pointers or DMA addresses. */
static bool valid_region(bool wide, u64 base, u64 len)
{
	return len && len <= SZ_64M &&
		base <= (wide ? U64_MAX : BIT_ULL(32)) - len;
}

static int sync_read(struct alioth_sahara *s, u64 address, u32 len)
{
	s->expected = len;
	if (s->wide) {
		header(s->buf, MEMORY_READ64, 24);
		put_unaligned_le64(address, s->buf + 8);
		put_unaligned_le64(len, s->buf + 16);
		return 24;
	}
	header(s->buf, MEMORY_READ, 16);
	put_unaligned_le32(address, s->buf + 8);
	put_unaligned_le32(len, s->buf + 12);
	return 16;
}

/*
 * The remote sends three words and two 20-byte strings per region.
 * Ignore all names. Only retain the extents needed to finish this exchange.
 */
static int sync_table(struct alioth_sahara *s)
{
	u8 *p = s->buf;
	u64 total = 0;
	u32 i;

	for (i = 0; i < s->regions; i++, p += s->wide ? 64 : 52) {
		struct sync_region *r = &s->region[i];

		r->base = s->wide ? get_unaligned_le64(p + 8) : get_unaligned_le32(p + 4);
		r->size = s->wide ? get_unaligned_le64(p + 16) : get_unaligned_le32(p + 8);
		if (!valid_region(s->wide, r->base, r->size) || r->size > SZ_64M - total)
			return -ERANGE;
		total += r->size;
	}
	s->state = PAYLOAD;
	s->index = 0;
	return 0;
}

static int sync_next(struct alioth_sahara *s)
{
	struct sync_region *r;
	u32 len;

	if (s->count != s->expected)
		return -EPROTO;
	if (s->state == TABLE && sync_table(s))
		return -ERANGE;
	memzero_explicit(s->buf, s->count);
	if (s->index == s->regions) {
		memzero_explicit(s->region, sizeof(s->region));
		s->state = WAIT_RESET;
		return header(s->buf, RESET, 8);
	}
	r = &s->region[s->index];
	len = min_t(u64, r->size, SYNC_CHUNK);
	/* A 16-byte error reply must never be accepted as a data chunk. */
	if (len == 16)
		len = 8;
	sync_read(s, r->base, len);
	r->base += len;
	r->size -= len;
	if (!r->size)
		s->index++;
	return s->wide ? 24 : 16;
}

static int next_packet(struct alioth_sahara *s)
{
	u8 *p = s->buf;
	u64 base, size;
	u32 mode, cmd, stride;

	if (s->tx)
		return s->left ? image_chunk(s) : 0;
	if (s->state == TABLE || s->state == PAYLOAD)
		return sync_next(s);
	if (s->count < 8 || get_unaligned_le32(p + 4) != s->count)
		return -EPROTO;
	cmd = get_unaligned_le32(p);
	switch (cmd) {
	case HELLO:
		if (s->state != IDLE || s->count != 48 ||
		    get_unaligned_le32(p + 8) != 2 || get_unaligned_le32(p + 12) > 2)
			return -EPROTO;
		mode = get_unaligned_le32(p + 20);
		if (mode > 3 || (!s->sync && mode == 2))
			return -EPROTO;
		header(p, HELLO_RESP, 48);
		put_unaligned_le32(2, p + 8);
		put_unaligned_le32(2, p + 12);
		put_unaligned_le32(s->sync ? 2 : mode, p + 20);
		s->state = s->sync ? SYNC : (mode == 3 ? COMMAND : IMAGE);
		return 48;
	case CMD_READY:
		if (s->state != COMMAND || s->count != 8)
			return -EPROTO;
		/* Use the staged DDR training image. No command execution. */
		s->state = IDLE;
		return header(p, SWITCH_MODE, 12);
	case READ_DATA:
		if (s->state != IMAGE || s->count != 20)
			return -EPROTO;
		return read_image(s);
	case END_IMAGE:
		if (s->state != IMAGE || s->count != 16 || !s->fw ||
		    s->image != get_unaligned_le32(p + 8) || get_unaligned_le32(p + 12))
			return -EPROTO;
		put_image(s);
		s->state = WAIT_DONE;
		return header(p, DONE, 8);
	case MEMORY_DEBUG:
	case MEMORY_DEBUG64:
		s->wide = cmd == MEMORY_DEBUG64;
		if (s->state != SYNC || s->count != (s->wide ? 24 : 16))
			return -EPROTO;
		base = s->wide ? get_unaligned_le64(p + 8) : get_unaligned_le32(p + 8);
		size = s->wide ? get_unaligned_le64(p + 16) : get_unaligned_le32(p + 12);
		stride = s->wide ? 64 : 52;
		if (!valid_region(s->wide, base, size) || size % stride ||
		    size / stride > SYNC_REGIONS)
			return -ERANGE;
		s->regions = size / stride;
		s->state = TABLE;
		return sync_read(s, base, size);
	case DONE_RESP:
	case RESET_RESP:
		if (s->state != (cmd == DONE_RESP ? WAIT_DONE : WAIT_RESET) ||
		    s->count != (cmd == DONE_RESP ? 12 : 8))
			return -EPROTO;
		s->state = IDLE;
		if (s->sync)
			pm_relax(&s->mdev->dev);
		return 0;
	default:
		return -EOPNOTSUPP;
	}
}

static void sahara_work(struct work_struct *work)
{
	struct alioth_sahara *s = container_of(work, struct alioth_sahara, work);
	int ret;

	if (s->status)
		goto stop;
	ret = next_packet(s);
	if (ret < 0)
		goto stop;
	if (!ret)
		memzero_explicit(s->buf, SAHARA_MTU);
	if (!mhi_queue_buf(s->mdev, ret ? DMA_TO_DEVICE : DMA_FROM_DEVICE,
			   s->buf, ret ? (size_t)ret : SAHARA_MTU, MHI_EOT))
		return;
stop:
	put_image(s);
	memzero_explicit(s->buf, SAHARA_MTU);
	memzero_explicit(s->region, sizeof(s->region));
	if (s->status != -ENOTCONN)
		dev_warn_ratelimited(&s->mdev->dev, "Sahara exchange stopped\n");
}

static void complete_packet(struct mhi_device *mdev, struct mhi_result *r)
{
	struct alioth_sahara *s = dev_get_drvdata(&mdev->dev);

	if (s->sync && !r->transaction_status && r->dir == DMA_FROM_DEVICE)
		pm_wakeup_event(&mdev->dev, 1000);
	s->tx = r->dir == DMA_TO_DEVICE;
	s->status = r->transaction_status;
	s->count = r->bytes_xferd;
	schedule_work(&s->work);
}

static int sahara_probe(struct mhi_device *mdev, const struct mhi_device_id *id)
{
	struct alioth_sahara *s;
	int ret;

	if (!mdev->mhi_cntrl->name || strcmp(mdev->mhi_cntrl->name, "qcom-sdx55m-alioth"))
		return -ENODEV;
	s = devm_kzalloc(&mdev->dev, sizeof(*s), GFP_KERNEL);
	if (!s)
		return -ENOMEM;
	s->buf = devm_kzalloc(&mdev->dev, SAHARA_MTU, GFP_KERNEL);
	if (!s->buf)
		return -ENOMEM;
	s->sync = id->driver_data;
	s->mdev = mdev;
	INIT_WORK(&s->work, sahara_work);
	dev_set_drvdata(&mdev->dev, s);
	ret = mhi_prepare_for_transfer(mdev);
	if (ret)
		return ret;
	return mhi_queue_buf(mdev, DMA_FROM_DEVICE, s->buf, SAHARA_MTU, MHI_EOT);
}

static void sahara_remove(struct mhi_device *mdev)
{
	struct alioth_sahara *s = dev_get_drvdata(&mdev->dev);

	/* MHI core has already suspended and drained both channels. */
	cancel_work_sync(&s->work);
	put_image(s);
	memzero_explicit(s->buf, SAHARA_MTU);
	memzero_explicit(s->region, sizeof(s->region));
}

static const struct mhi_device_id sahara_ids[] = {
	{ .chan = "SAHARA" },
	{ .chan = "SAHARA_EFS", .driver_data = 1 },
	{}
};
MODULE_DEVICE_TABLE(mhi, sahara_ids);

static struct mhi_driver alioth_sahara_driver = {
	.id_table = sahara_ids,
	.probe = sahara_probe,
	.remove = sahara_remove,
	.ul_xfer_cb = complete_packet,
	.dl_xfer_cb = complete_packet,
	.driver.name = "alioth_sahara",
};
module_mhi_driver(alioth_sahara_driver);

MODULE_DESCRIPTION("Volatile SDX55M Sahara transport for Xiaomi alioth");
MODULE_LICENSE("GPL");
