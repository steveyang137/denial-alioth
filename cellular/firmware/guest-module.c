// SPDX-License-Identifier: GPL-2.0-only
/* This fixture only runs from PID 1 on ARM64 virt. No bus is registered. */
#include <linux/of.h>
#include <linux/sched.h>
#include "sahara.inc"

#ifndef CONFIG_ARM64
#error This guest test is restricted to ARM64
#endif

#define TEST_SIZE 131111U
enum { EMPTY, SHORT_NAME, COMPLETE, WIDE };
static int phase = -1;
module_param(phase, int, 0);

#ifdef FWGUEST_STARTUP
#define LAST_PHASE WIDE
#define TERMINAL FINISHED

/* Exercise the kernel's actual sysfs formatter without registering a driver.
 * No transfer device probed here, so the SBL and AMSS counters remain zero.
 */
static int check_status(bool present)
{
	char *page = (char *)get_zeroed_page(GFP_KERNEL);
	const char *expected = present ?
		"sbl=0 amss=0 requested=0000077622b30140 ended=0000077622b30140 "
		"last=42 unknown=0 error=none\n" :
		"sbl=0 amss=0 requested=0000004000000000 ended=0000000000000000 "
		"last=38 unknown=0 error=missing\n";
	int ret = -EINVAL;

	if (!page)
		return -ENOMEM;
	if (sahara_groups[0]->attrs[0] == &driver_attr_boot_status.attr &&
	    driver_attr_boot_status.show(NULL, page) == strlen(expected) &&
	    !strcmp(page, expected))
		ret = 0;
	free_page((unsigned long)page);
	return ret;
}
#else
#define LAST_PHASE COMPLETE
#define TERMINAL IDLE
#endif

static int lookup(struct device *dev, const char *name, u32 id, bool direct, bool present)
{
	const struct firmware *fw = NULL;
	int ret;
	u32 i;

	ret = direct ? request_firmware_direct(&fw, name, dev) : request_firmware(&fw, name, dev);
	if (!present) {
		if (ret == -ENOENT && !fw)
			return 0;
		release_firmware(fw);
		return -EINVAL;
	}
	if (ret)
		return ret;
	ret = -EINVAL;
	if (fw->size != TEST_SIZE)
		goto out;
	for (i = 0; i < TEST_SIZE; i++)
		if (fw->data[i] != (u8)(id + 31 * i + (i >> 8)))
			goto out;
	ret = 0;
out:
	release_firmware(fw);
	return ret;
}

static void receive(struct alioth_sahara *s, u32 cmd, u32 len)
{
	s->tx = false;
	s->count = header(s->buf, cmd, len);
}

static bool hello(struct alioth_sahara *s, u32 mode)
{
	receive(s, HELLO, 48);
	put_unaligned_le32(2, s->buf + 8);
	put_unaligned_le32(1, s->buf + 12);
	put_unaligned_le32(mode, s->buf + 20);
	return next_packet(s) == 48 && get_unaligned_le32(s->buf) == HELLO_RESP &&
		get_unaligned_le32(s->buf + 20) == mode;
}

static int transfer(struct alioth_sahara *s, u32 id, u32 offset, u32 length)
{
	int n;
	u32 i;

#ifdef FWGUEST_STARTUP
	/* Start each file with READ_DATA64 and reread its header with READ_DATA. */
	if (phase == WIDE && offset) {
		receive(s, READ_DATA64, 32);
		put_unaligned_le64(id, s->buf + 8);
		put_unaligned_le64(offset, s->buf + 16);
		put_unaligned_le64(length, s->buf + 24);
	} else
#endif
	{
		receive(s, READ_DATA, 20);
		put_unaligned_le32(id, s->buf + 8);
		put_unaligned_le32(offset, s->buf + 12);
		put_unaligned_le32(length, s->buf + 16);
	}
	n = next_packet(s);
	if (phase < COMPLETE) {
		if (n != 8 || s->state != WAIT_RESET || get_unaligned_le32(s->buf) != RESET || s->fw)
			return -EINVAL;
		receive(s, RESET_RESP, 8);
		return next_packet(s) || s->state != TERMINAL ? -EINVAL : 0;
	}
	while (length) {
		if (n != min(length, SAHARA_MTU) || !s->fw || s->image != id || s->state != IMAGE)
			return -EINVAL;
		for (i = 0; i < n; i++, offset++)
			if (s->buf[i] != (u8)(id + 31 * offset + (offset >> 8)))
				return -EINVAL;
		length -= n;
		s->tx = true;
		n = next_packet(s);
	}
	return n || s->left ? -EINVAL : 0;
}

static int exercise(struct alioth_sahara *s)
{
	struct device *dev = &s->mdev->dev;
	bool present = phase >= COMPLETE;
	unsigned int count = 0;
	u32 id;

	if (lookup(dev, "qcom/sdx55m/sbl1.mbn", 21, false, present) ||
	    lookup(dev, "qcom/sdx55m/xbl_cfg.elf", 38, true, phase == SHORT_NAME))
		return -EINVAL;
	if (!hello(s, 3) || s->state != COMMAND)
		return -EPROTO;
	receive(s, CMD_READY, 8);
	if (next_packet(s) != 12 || get_unaligned_le32(s->buf) != SWITCH_MODE ||
	    get_unaligned_le32(s->buf + 8) || s->state != IDLE)
		return -EPROTO;
	for (id = 0; id < ARRAY_SIZE(images); id++) {
		if (!images[id])
			continue;
		count++;
		if (lookup(dev, images[id], id, true, present))
			return -EINVAL;
#ifdef FWGUEST_STARTUP
		/* A missing file ends the patched SBL exchange. Probe all names
		 * directly but issue just one packet request, for the renamed file.
		 */
		if (!present && id != 38)
			continue;
#endif
		if (!hello(s, 0) || s->state != IMAGE || transfer(s, id, 7, TEST_SIZE - 7))
			return -EINVAL;
		if (!present)
			continue;
		/* Exercise an independent, nonsequential read on the open image. */
		if (transfer(s, id, 0, 13))
			return -EINVAL;
		receive(s, END_IMAGE, 16);
		put_unaligned_le32(id, s->buf + 8);
		if (next_packet(s) != 8 || get_unaligned_le32(s->buf) != DONE ||
		    s->fw || s->state != WAIT_DONE)
			return -EPROTO;
		receive(s, DONE_RESP, 12);
		put_unaligned_le32(count == 17, s->buf + 8);
		if (next_packet(s) || s->state != (count == 17 ? TERMINAL : IDLE))
			return -EPROTO;
	}
#ifdef FWGUEST_STARTUP
	if (check_status(present))
		return -EINVAL;
#endif
	return count == 17 ? 0 : -EINVAL;
}

static void fixture_release(struct device *dev)
{
	kfree(to_mhi_device(dev));
}

static int __init fwguest_init(void)
{
	struct alioth_sahara s = {};
	int ret;

	if (task_pid_nr(current) != 1 || !of_machine_is_compatible("linux,dummy-virt") ||
	    phase < EMPTY || phase > LAST_PHASE)
		return -ENODEV;
	s.mdev = kzalloc_obj(*s.mdev);
	if (!s.mdev)
		return -ENOMEM;
	device_initialize(&s.mdev->dev);
	s.mdev->dev.release = fixture_release;
	ret = dev_set_name(&s.mdev->dev, "fwguest");
	if (ret)
		goto out;
	s.buf = kzalloc(SAHARA_MTU, GFP_KERNEL);
	if (!s.buf) {
		ret = -ENOMEM;
		goto out;
	}
	ret = exercise(&s);
	put_image(&s);
	kfree(s.buf);
out:
	put_device(&s.mdev->dev);
	return ret;
}

static void __exit fwguest_exit(void) {}
module_init(fwguest_init);
module_exit(fwguest_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Disposable ARM64 virt synthetic X55 firmware test");
