// SPDX-License-Identifier: GPL-2.0-only
/* ARM64 virt guest unit test. No PCI device registration or hardware access. */
#include <linux/module.h>
#include <linux/of.h>
#include <linux/pci.h>
#include <linux/sched.h>

static struct pci_bus bus = { .number = 1, .domain_nr = 2 };
static struct pci_dev endpoint = {
	.bus = &bus,
	.vendor = 0x17cb, .device = 0x0306,
	.subsystem_vendor = 0x17cb, .subsystem_device = 0x010c,
};

static int __init match_init(void)
{
	const struct pci_device_id *id;
	const struct pci_driver *pci;
	struct device_driver *driver;
	int ret = -EINVAL;

	/* Only the serial, single-process fixture can load and unload modules.
	 * PID 1 checks that the controller gate is N before invoking this test.
	 */
	if (task_pid_nr(current) != 1 || !of_machine_is_compatible("linux,dummy-virt"))
		return -ENODEV;
	driver = driver_find("alioth-x55-pci", &pci_bus_type);
	if (!driver || !driver->owner || !try_module_get(driver->owner))
		return -ENODEV;
	pci = to_pci_driver(driver);
	if (!pci->id_table || !pci->probe)
		goto out;

	/* Hold the board ID fixed, then vary just one subsystem bit. */
	endpoint.subsystem_device ^= 1;
	id = pci_match_id(pci->id_table, &endpoint);
	endpoint.subsystem_device ^= 1;
	if (id)
		goto out;
	id = pci_match_id(pci->id_table, &endpoint);
	if (id != pci->id_table)
		goto out;

	/* The synthetic object is never on a bus and has no resources. */
	if (pci->probe(&endpoint, id) != -ENODEV || pci_get_drvdata(&endpoint))
		goto out;
	ret = 0;
out:
	module_put(driver->owner);
	return ret;
}

static void __exit match_exit(void) {}
module_init(match_init);
module_exit(match_exit);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Guest-only alioth X55M PCI ID and disabled callback check");
