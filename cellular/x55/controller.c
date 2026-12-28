// SPDX-License-Identifier: GPL-2.0-only
/*
 * PCI front-end for the flashless X55M on Xiaomi alioth.
 * build.py imports the Linux 7.2 MHI PCI implementation and the guard4
 * channel layout into a private Kbuild tree. There is no generic profile.
 */
#include "profile.inc"

static bool alioth_sdx55m;
module_param(alioth_sdx55m, bool, 0400);
MODULE_PARM_DESC(alioth_sdx55m, "Permit firmware upload to the alioth SDX55M");

#include "selector.h"
MODULE_DEVICE_TABLE(pci, alioth_x55_ids);

#include "host.inc"

static struct pci_driver alioth_x55_driver = {
	.name = "alioth-x55-pci",
	.id_table = alioth_x55_ids,
	.probe = mhi_pci_probe,
	.remove = mhi_pci_remove,
	.shutdown = mhi_pci_shutdown,
	.err_handler = &mhi_pci_err_handler,
	.driver.pm = &mhi_pci_pm_ops,
};
module_pci_driver(alioth_x55_driver);

MODULE_DESCRIPTION("Xiaomi alioth flashless SDX55M PCI controller");
MODULE_LICENSE("GPL");
