/* SPDX-License-Identifier: GPL-2.0-only */
/* One controller, one firmware transfer. Leave pcim's enable reference
 * alone. Save the endpoint in D0 after M3 so power4's PCI PM core and
 * dw_pcie_suspend_noirq() will not deliberately reset this flashless EP.
 */
static bool x55_accessible(struct pci_dev *pdev)
{
	u16 command;

	return pci_is_enabled(pdev) && pdev->current_state == PCI_D0 &&
	       pci_device_is_present(pdev) &&
	       !pci_read_config_word(pdev, PCI_COMMAND, &command) &&
	       command != 0xffff && (command & PCI_COMMAND_MEMORY);
}

static int x55_sleep_fault(struct pci_dev *pdev, struct mhi_controller *mhi)
{
	/* Fail the status ABI too. The service watches it, withdraws the
	 * reading and unloads the controller outside the PM device locks.
	 */
	if (x55_accessible(pdev))
		pci_clear_master(pdev);
	trial_status(mhi, MHI_CB_FATAL_ERROR);
	return -EIO;
}

static int x55_suspend(struct device *dev)
{
	struct pci_dev *pdev = to_pci_dev(dev);
	struct mhi_controller *mhi = dev_get_drvdata(dev);
	int ret;

	if (!mhi)
		return -ENODEV;
	if (atomic_read(&stage) != AMSS)
		return -EBUSY;
	if (!x55_accessible(pdev))
		return x55_sleep_fault(pdev, mhi);
	ret = mhi_pm_suspend(mhi);
	if (ret == -EBUSY || ret == -EAGAIN)
		return -EBUSY;
	if (ret || atomic_read(&stage) != AMSS)
		return x55_sleep_fault(pdev, mhi);
	pci_clear_master(pdev);
	if (pci_save_state(pdev))
		return x55_sleep_fault(pdev, mhi);
	return 0;
}

static int x55_resume(struct device *dev)
{
	struct pci_dev *pdev = to_pci_dev(dev);
	struct mhi_controller *mhi = dev_get_drvdata(dev);

	if (!mhi)
		return -ENODEV;
	/* The core restores configuration before .resume. Never enable DMA
	 * for a device which reset while the AP slept.
	 */
	if (atomic_read(&stage) != AMSS || !x55_accessible(pdev) ||
	    mhi_get_mhi_state(mhi) != MHI_STATE_M3 ||
	    mhi_get_exec_env(mhi) != MHI_EE_AMSS)
		return x55_sleep_fault(pdev, mhi);
	pci_set_master(pdev);
	if (mhi_pm_resume(mhi) || atomic_read(&stage) != AMSS)
		return x55_sleep_fault(pdev, mhi);
	return 0;
}

static int x55_freeze(struct device *dev)
{
	/* The systemd unit stops before hibernation. Reject a direct
	 * hibernation request if this controller is still bound.
	 */
	return -EBUSY;
}

static void x55_power_down(struct pci_dev *pdev, struct mhi_controller *mhi)
{
	bool accessible = x55_accessible(pdev);
	bool graceful = accessible && atomic_read(&stage) != FAILED;

	if (accessible && !graceful)
		pci_clear_master(pdev);
	mhi_power_down(mhi, graceful);
	if (graceful)
		pci_clear_master(pdev);
}

static const struct dev_pm_ops x55_pm = {
	.suspend = x55_suspend,
	.resume = x55_resume,
	.freeze = x55_freeze,
	.poweroff = x55_freeze,
};
