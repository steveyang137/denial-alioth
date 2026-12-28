// SPDX-License-Identifier: GPL-2.0-only
/* One flashless boot on the temporary K40 tree. No WWAN or recovery work. */
#include "profile.inc"
#include "pci.inc"

extern void alioth_sahara_abort(void);

static bool alioth_sdx55m;
module_param(alioth_sdx55m, bool, 0400);
MODULE_PARM_DESC(alioth_sdx55m, "Permit one X55M RAM startup on alioth");

#include "selector.h"
MODULE_DEVICE_TABLE(pci, alioth_x55_ids);

/* This board has exactly one eligible function. Keep failures latched even
 * if the PCI core tries to probe the same function again.
 */
enum trial_stage {
	IDLE, CLAIM, IRQS, REGISTER, PREPARE, CHECK_PBL, BHI, AMSS, FAILED,
};
static atomic_t stage = ATOMIC_INIT(IDLE);

static ssize_t boot_status_show(struct device_driver *driver, char *buf)
{
	static const char * const names[] = {
		[IDLE] = "idle", [CLAIM] = "claim", [IRQS] = "irq",
		[REGISTER] = "register", [PREPARE] = "prepare",
		[CHECK_PBL] = "check_pbl", [BHI] = "bhi", [AMSS] = "amss",
		[FAILED] = "failed",
	};

	return sysfs_emit(buf, "%s\n", names[atomic_read(&stage)]);
}

static struct driver_attribute driver_attr_boot_status =
	__ATTR(boot_status, 0400, boot_status_show, NULL);
static struct attribute *trial_attrs[] = { &driver_attr_boot_status.attr, NULL };
ATTRIBUTE_GROUPS(trial);

/* Only read the MHI core's cached state while this PCI function is bound.
 * A failed request_firmware/BHI transfer need not generate a status callback.
 */
static ssize_t x55_state_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct mhi_controller *mhi = dev_get_drvdata(dev);
	unsigned long flags;
	enum mhi_ee_type ee;
	enum mhi_state state;
	u32 pm;

	if (!mhi)
		return -ENODEV;
	read_lock_irqsave(&mhi->pm_lock, flags);
	pm = mhi->pm_state;
	ee = mhi->ee;
	state = mhi->dev_state;
	read_unlock_irqrestore(&mhi->pm_lock, flags);

	if (pm == MHI_PM_FW_DL_ERR)
		return sysfs_emit(buf, "firmware_error\n");
	if (MHI_PM_IN_ERROR_STATE(pm) || state == MHI_STATE_SYS_ERR)
		return sysfs_emit(buf, "controller_error\n");
	if (ee == MHI_EE_AMSS)
		return sysfs_emit(buf, "amss\n");
	if (ee == MHI_EE_SBL)
		return sysfs_emit(buf, "sbl\n");
	if (ee == MHI_EE_PBL)
		return sysfs_emit(buf, "pbl\n");
	return sysfs_emit(buf, "transition\n");
}

static DEVICE_ATTR(x55_state, 0400, x55_state_show, NULL);
static struct attribute *bound_attrs[] = { &dev_attr_x55_state.attr, NULL };
ATTRIBUTE_GROUPS(bound);

static bool trial_tree(void)
{
	struct device_node *chosen = of_find_node_by_path("/chosen");
	const char *value;
	bool match;
	int len;

	if (!chosen)
		return false;
	value = of_get_property(chosen, "denial,x55-boot", &len);
	match = value && len == sizeof("v1") && !memcmp(value, "v1", len);
	of_node_put(chosen);
	return match;
}

static void trial_status(struct mhi_controller *mhi, enum mhi_callback reason)
{
	switch (reason) {
	case MHI_CB_EE_MISSION_MODE:
		if (mhi->ee == MHI_EE_AMSS &&
		    atomic_cmpxchg(&stage, BHI, AMSS) == BHI)
			break;
		fallthrough;
	case MHI_CB_EE_RDDM:
	case MHI_CB_SYS_ERROR:
	case MHI_CB_FATAL_ERROR:
		/* SYS_ERROR runs before the core can requeue a PBL transition.
		 * Do not offer another image after a failed or repeated start.
		 */
		WRITE_ONCE(mhi->fw_image, NULL);
		alioth_sahara_abort();
		atomic_set(&stage, FAILED);
		break;
	default:
		break;
	}
}

static int trial_probe(struct pci_dev *pdev, const struct pci_device_id *id)
{
	const struct mhi_pci_dev_info *info = mhi_pci_get_dev_info(pdev, id);
	struct mhi_controller *mhi;
	int ret;

	if (!info || !trial_tree() || atomic_cmpxchg(&stage, IDLE, CLAIM) != IDLE)
		return -ENODEV;
	mhi = devm_kzalloc(&pdev->dev, sizeof(*mhi), GFP_KERNEL);
	if (!mhi)
		return -ENOMEM;
	mhi->cntrl_dev = &pdev->dev;
	mhi->iova_stop = DMA_BIT_MASK(info->dma_data_width);
	mhi->fw_image = info->fw;
	mhi->read_reg = mhi_pci_read_reg;
	mhi->write_reg = mhi_pci_write_reg;
	mhi->status_cb = trial_status;
	mhi->runtime_get = mhi_pci_runtime_get;
	mhi->runtime_put = mhi_pci_runtime_put;
	mhi->mru = info->mru_default;
	mhi->name = info->name;

	ret = mhi_pci_claim(mhi, info->bar_num, mhi->iova_stop);
	if (ret)
		return ret;
	atomic_set(&stage, IRQS);
	ret = mhi_pci_get_irqs(mhi, info->config);
	if (ret)
		goto clear_master;
	atomic_set(&stage, REGISTER);
	ret = mhi_register_controller(mhi, info->config);
	if (ret)
		goto clear_master;
	atomic_set(&stage, PREPARE);
	ret = mhi_prepare_for_power_up(mhi);
	if (ret)
		goto unregister;
	atomic_set(&stage, CHECK_PBL);
	if (mhi_get_exec_env(mhi) != MHI_EE_PBL ||
	    mhi_get_mhi_state(mhi) == MHI_STATE_SYS_ERR) {
		ret = -EIO;
		goto unprepare;
	}

	atomic_set(&stage, BHI);
	ret = mhi_async_power_up(mhi);
	if (ret)
		goto unprepare;
	pci_set_drvdata(pdev, mhi);
	return 0;

unprepare:
	mhi_unprepare_after_power_down(mhi);
unregister:
	mhi_unregister_controller(mhi);
clear_master:
	pci_clear_master(pdev);
	return ret;
}

static void trial_remove(struct pci_dev *pdev)
{
	struct mhi_controller *mhi = pci_get_drvdata(pdev);

	if (!mhi)
		return;
	pci_set_drvdata(pdev, NULL);
	alioth_sahara_abort();
	mhi_power_down(mhi, true);
	pci_clear_master(pdev);
	mhi_unprepare_after_power_down(mhi);
	mhi_unregister_controller(mhi);
}

static void trial_shutdown(struct pci_dev *pdev)
{
	trial_remove(pdev);
	pci_set_power_state(pdev, PCI_D3hot);
}

static struct pci_driver alioth_x55_driver = {
	.name = "alioth-x55-pci",
	.id_table = alioth_x55_ids,
	.probe = trial_probe,
	.remove = trial_remove,
	.shutdown = trial_shutdown,
	.groups = trial_groups,
	.dev_groups = bound_groups,
};
module_pci_driver(alioth_x55_driver);

MODULE_DESCRIPTION("Single X55M boot trial on Xiaomi alioth");
MODULE_LICENSE("GPL");
