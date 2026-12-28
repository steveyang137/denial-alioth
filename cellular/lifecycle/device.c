// SPDX-License-Identifier: GPL-2.0-only
/* QEMU only. A busless device, no PCI registration, MMIO, image or data channels. */
#include <linux/completion.h>
#include <linux/mhi.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/pci.h>
#include <linux/pm_runtime.h>
#include <linux/timer.h>
#include <linux/workqueue.h>
#include "types.inc"

static struct pci_dev endpoint;
static struct mhi_pci_device host;
static struct mhi_device dummy = { .dev.init_name = "dummy-mhi" };
static unsigned int calls, resumes, m3, m0, reads, recoveries, disabled;
static bool missing, overlap;
static DECLARE_COMPLETION(recovering);
static DECLARE_COMPLETION(proceed);
#define CHECK(x) do { if (!(x)) pr_err("FAIL " #x "\n"); } while (0)

/* The real mhi.ko executes its suspend and resume state machine. Only the
 * controller's two register callbacks are replaced by immediate replies.
 */
static int state_read(struct mhi_controller *c, void __iomem *addr, u32 *value)
{
	CHECK(addr == c->regs + MHISTATUS || addr == c->regs + MHICTRL);
	*value = FIELD_PREP(MHISTATUS_MHISTATE_MASK, c->dev_state);
	return 0;
}

static void state_write(struct mhi_controller *c, void __iomem *addr, u32 value)
{
	CHECK(addr == c->regs + MHICTRL);
	c->dev_state = FIELD_GET(MHICTRL_MHISTATE_MASK, value);
	if (c->dev_state == MHI_STATE_M3) {
		CHECK(c->pm_state == MHI_PM_M3_ENTER);
		c->pm_state = MHI_PM_M3;
		m3++;
	} else {
		CHECK(c->dev_state == MHI_STATE_M0 && c->pm_state == MHI_PM_M3_EXIT);
		c->pm_state = MHI_PM_M0;
		m0++;
	}
}

static int read_vendor(struct pci_dev *pdev, int offset, u16 *value)
{
	CHECK(pdev == &endpoint && offset == PCI_VENDOR_ID);
	*value = missing ? 0xffff : 0x17cb;
	missing = false;
	reads++;
	return 0;
}

/* Finish recovery only after the first timer deletion, at work drain. */
static int recovered(struct mhi_controller *c)
{
	c->ee = MHI_EE_AMSS;
	c->status_cb(c, MHI_CB_EE_MISSION_MODE);
	complete(&recovering);
	if (!wait_for_completion_timeout(&proceed, 3 * HZ))
		return -ETIMEDOUT;
	recoveries++;
	return 0;
}

static bool drain(struct work_struct *work)
{
	if (overlap) {
		CHECK(work == &host.recovery_work && !timer_pending(&host.health_check_timer));
		CHECK(!test_bit(MHI_PCI_DEV_STARTED, &host.status));
		overlap = false;
		complete(&proceed);
	}
	return cancel_work_sync(work);
}

#define pci_read_config_word read_vendor
#define pci_set_power_state(p, s) do { CHECK((s) == PCI_D0); } while (0)
#define pci_load_saved_state(p, s) do { } while (0)
#define pci_restore_state(p) do { } while (0)
#define pci_try_reset_function(p) (-EIO)
#define pci_set_master(p) do { } while (0)
#define pci_disable_device(p) do { disabled++; } while (0)
#define pci_enable_device(p) (disabled-- == 1 ? 0 : -EINVAL)
#define pci_wake_from_d3(p, flag) do { CHECK(!!(flag) == !!disabled); } while (0)
#define pci_disable_sriov(p) do { } while (0)
#define mhi_prepare_for_power_up(c) 0
#define mhi_sync_power_up(c) recovered(c)
#define mhi_power_down(c, graceful) do { } while (0)
#define mhi_unprepare_after_power_down(c) do { } while (0)
#define mhi_soc_reset(c) do { CHECK(false); } while (0)
#define mhi_unregister_controller(c) CHECK((c) == &host.mhi_cntrl)
#define cancel_work_sync drain
#include "callbacks.inc"
#undef cancel_work_sync

static void hold_recovery(void)
{
	/* Trigger the real timer and work once per controlled interleaving. */
	timer_delete_sync(&host.health_check_timer);
	reinit_completion(&recovering);
	reinit_completion(&proceed);
	reads = 0;
	missing = true;
	mod_timer(&host.health_check_timer, jiffies + 1);
	CHECK(wait_for_completion_timeout(&recovering, 3 * HZ));
	CHECK(reads == 2);
	overlap = true;
}

static void report(const char *stage)
{
	pr_notice("trial %s depth=%u timer=%d disabled=%u M3=%u M0=%u\n", stage,
		  endpoint.dev.power.disable_depth, timer_pending(&host.health_check_timer),
		  disabled, m3, m0);
}

static int suspend_trial(struct device *dev)
{
	struct mhi_controller *c = &host.mhi_cntrl;
	int ret;

	calls++;
	atomic_set(&c->pending_pkts, calls == 1);
	atomic_set(&c->dev_wake, calls == 2);
	c->ee = calls == 4 ? MHI_EE_SBL : MHI_EE_AMSS;
	if (calls == 3)
		hold_recovery();
	ret = mhi_pci_suspend(dev);
	CHECK(ret == (calls <= 2 ? -EBUSY : 0));
	CHECK(test_bit(MHI_PCI_DEV_SUSPENDED, &host.status) == !ret);
	if (ret)
		report(calls == 1 ? "pending" : "wake");
	else if (calls == 3) {
		CHECK(!overlap && recoveries == 1 && disabled == 1);
		CHECK(test_bit(MHI_PCI_DEV_STARTED, &host.status));
		report("suspended");
	} else
		CHECK(!timer_pending(&host.health_check_timer) && disabled == 1);
	return ret;
}

static int resume_trial(struct device *dev)
{
	int ret;

	if (calls == 3)
		CHECK(reads == 2);
	ret = mhi_pci_resume(dev);
	resumes++;
	CHECK(!ret && !test_bit(MHI_PCI_DEV_SUSPENDED, &host.status));
	report(calls == 3 ? "AMSS" : "SBL");
	return ret;
}

static const struct dev_pm_ops trial_pm = {
	.suspend = suspend_trial,
	.resume = resume_trial,
};

static void release_trial(struct device *dev) {}
static const struct device_type trial_type = {
	.name = "alioth-mhi-trial",
	.pm = &trial_pm,
	.release = release_trial,
};

static int __init trial_init(void)
{
	struct mhi_controller *c = &host.mhi_cntrl;
	struct device *dev = &endpoint.dev;
	static u8 memory[MHISTATUS + 4];
	int err;

	if (!of_machine_is_compatible("linux,dummy-virt"))
		return -ENODEV;
	dev->type = &trial_type;
	dev->init_name = "alioth-mhi-trial";
	err = device_register(dev);
	if (err) {
		put_device(dev);
		return err;
	}
	dev_set_drvdata(dev, &host);
	c->cntrl_dev = dev;
	c->mhi_dev = &dummy;
	c->pm_state = MHI_PM_M0;
	c->dev_state = MHI_STATE_M0;
	c->regs = (void __iomem *)memory;
	c->read_reg = state_read;
	c->write_reg = state_write;
	c->status_cb = mhi_pci_status_cb;
	c->wake_get = mhi_pci_wake_get_nop;
	c->wake_put = mhi_pci_wake_put_nop;
	c->wake_toggle = mhi_pci_wake_toggle_nop;
	c->timeout_ms = 100;
	rwlock_init(&c->pm_lock);
	init_waitqueue_head(&c->state_event);
	INIT_LIST_HEAD(&c->lpm_chans);
	INIT_WORK(&host.recovery_work, mhi_pci_recovery_work);
	timer_setup(&host.health_check_timer, health_check, 0);
	set_bit(MHI_PCI_DEV_STARTED, &host.status);
	mod_timer(&host.health_check_timer, jiffies + HEALTH_CHECK_PERIOD);
	/* guard4 keeps the PCI probe reference even after mission mode. */
	CHECK(!pm_runtime_set_active(dev));
	pm_runtime_get_noresume(dev);
	pm_runtime_enable(dev);
	pm_runtime_forbid(dev);
	mhi_pci_status_cb(c, MHI_CB_EE_MISSION_MODE);
	CHECK(mhi_pci_runtime_get(c) >= 0);
	mhi_pci_runtime_put(c);
	CHECK(atomic_read(&dev->power.usage_count) == 1);
	report("online");
	return 0;
}

static void __exit trial_exit(void)
{
	struct device *dev = &endpoint.dev;

	CHECK(calls == 4 && resumes == 2 && m3 == 1 && m0 == 1 && !disabled);
	CHECK(atomic_read(&dev->power.usage_count) == 1);
	hold_recovery();
	mhi_pci_remove(&endpoint);
	CHECK(!overlap && recoveries == 2 && !test_bit(MHI_PCI_DEV_STARTED, &host.status));
	report("removed");
	/* Clean up the control case before releasing any memory. */
	timer_shutdown_sync(&host.health_check_timer);
	cancel_work_sync(&host.recovery_work);
	pm_runtime_allow(dev);
	while (dev->power.disable_depth)
		pm_runtime_enable(dev);
	pm_runtime_disable(dev);
	pm_runtime_put_noidle(dev);
	device_unregister(dev);
}

module_init(trial_init);
module_exit(trial_exit);
MODULE_DESCRIPTION("Synthetic MHI PCI lifecycle replay for dummy-virt");
MODULE_LICENSE("GPL");
