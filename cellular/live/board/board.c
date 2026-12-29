// SPDX-License-Identifier: GPL-2.0-only
/*
 * Activate the existing disabled RC2 and QMP PHY through OF reconfiguration.
 * The Qualcomm host driver has no remove callback. Once published, the
 * domain, PCI notifier and changesets have boot lifetime. The board contains
 * no MHI, modem firmware, radio control or storage operations.
 */
#include <linux/module.h>
#include <linux/pci.h>
#include <linux/of.h>
#include <linux/of_address.h>
#include <linux/of_platform.h>
#include <linux/platform_device.h>
#include <linux/slab.h>
#include <linux/delay.h>

#ifndef ALIOTH_GUEST
#define MACHINE "xiaomi,alioth"
#define RC "/soc@0/pcie@1c10000"
#define PORT RC "/pcie@0"
#define PHY "/soc@0/phy@1c16000"
#define REFERENCE "/soc@0/phy@1c06000"
#define PINS "/soc@0/pinctrl@f100000/pcie2-default-state"
#define GIC "/soc@0/interrupt-controller@17a00000"
#define HOST_COMPAT "qcom,pcie-sm8250"
#define PHY_COMPAT "qcom,sm8250-qmp-modem-pcie-phy"
#define PHY_DRIVER "qcom-qmp-pcie-phy"
#define ENDPOINT "pci17cb,0306"
#define RP_DEVFN 0
#define GICD_BASE 0x17a00000ULL
#define MBI_FRAME 0x17a10000ULL
#define MBI_FIRST 864

static bool known_endpoint(const struct pci_dev *p)
{
	return p->vendor == PCI_VENDOR_ID_QCOM && p->device == 0x0306 &&
	       p->subsystem_vendor == PCI_VENDOR_ID_QCOM &&
	       p->subsystem_device == 0x010c && !p->is_virtfn;
}
#endif
#define EP PORT "/wwan@0"
#define X55_DRIVER "alioth-x55-pci"

static struct device_node *port_node, *ep_node;
static struct of_changeset prep, attach, allow;
static bool enable;
static unsigned int phase;
static int fault;
module_param(enable, bool, 0400);
module_param(phase, uint, 0400);
module_param(fault, int, 0400);
MODULE_PARM_DESC(phase, "1 domain, 2 PHY, 3 host, 4 port, 5 endpoint");
MODULE_PARM_DESC(fault, "Latched negative errno, do not retry this boot");

#include "mbi.h"

bool alioth_x55_ready(struct pci_dev *p);
bool alioth_x55_irqs_ready(struct pci_dev *p, int count);

bool alioth_x55_ready(struct pci_dev *p)
{
	return smp_load_acquire(&phase) == 5 && !READ_ONCE(fault) &&
	       p->dev.of_node == ep_node && x55_msi_target(&p->dev) &&
	       dev_get_msi_domain(&p->dev) == x55_domain &&
	       of_device_is_available(ep_node) &&
	       of_property_read_bool(ep_node, "denial,x55-live") &&
	       device_has_driver_override(&p->dev) && !p->aspm_l0s_support &&
	       !p->bus->self->aspm_l0s_support;
}

/* Verify the live mappings again after PCI setup, before MHI power up. */
bool alioth_x55_irqs_ready(struct pci_dev *p, int count)
{
	struct iommu_domain *translation = iommu_get_domain_for_dev(&p->dev);
	struct irq_data *irq;
	struct x55_block *block;
	int i, virq;

	if (!alioth_x55_ready(p) || !translation || translation->type != IOMMU_DOMAIN_DMA ||
	    count != 4 || READ_ONCE(vectors) != count)
		return false;
	for (i = 0; i < count; i++) {
		virq = pci_irq_vector(p, i);
		if (virq <= 0)
			return false;
		irq = irq_domain_get_irq_data(x55_domain, virq);
		if (!irq || irq->chip != &x55_chip || irq->hwirq < MBI_FIRST ||
		    irq->hwirq >= MBI_FIRST + MBI_COUNT ||
		    !irq->parent_data || irq->parent_data->hwirq != irq->hwirq)
			return false;
		block = irq_data_get_irq_chip_data(irq);
		if (!block || block->dev != &p->dev ||
		    iommu_iova_to_phys(translation, block->doorbell) != MSI_DOORBELL)
			return false;
	}
	return true;
}

EXPORT_SYMBOL_GPL(alioth_x55_ready);
EXPORT_SYMBOL_GPL(alioth_x55_irqs_ready);

static int disable_l0s(struct pci_dev *p)
{
	u16 value;

	if (!pci_is_pcie(p) ||
	    pcie_capability_read_word(p, PCI_EXP_LNKCTL, &value))
		return -ENODEV;
	if (value & PCI_EXP_LNKCTL_ASPM_L0S) {
		if (pcie_capability_clear_word(p, PCI_EXP_LNKCTL, PCI_EXP_LNKCTL_ASPM_L0S) ||
		    pcie_capability_read_word(p, PCI_EXP_LNKCTL, &value) ||
		    (value & PCI_EXP_LNKCTL_ASPM_L0S))
			return -EIO;
	}
	/* Before pcie_aspm_init_link_state(), as for a PCI L0s quirk. */
	p->aspm_l0s_support = 0;
	return 0;
}

/* Keep the endpoint unavailable until it has a specific driver override.
 * Called before the device's add uevent and pci_bus_add_device().
 */
static int prepare_pci(struct pci_dev *p)
{
	int ret;

	if (!x55_msi_target(&p->dev) || dev_get_msi_domain(&p->dev) != x55_domain)
		return -ENODEV;
	if (p->dev.of_node == port_node) {
		if (READ_ONCE(phase) != 3 || pci_pcie_type(p) != PCI_EXP_TYPE_ROOT_PORT)
			return -EINVAL;
		ret = disable_l0s(p);
		if (!ret)
			WRITE_ONCE(phase, 4);
		return ret;
	}
	if (READ_ONCE(phase) != 4 || p->dev.driver || device_has_driver_override(&p->dev) ||
	    of_device_is_available(ep_node))
		return -EBUSY;
	ret = disable_l0s(p);
	if (ret)
		return ret;
	ret = device_set_driver_override(&p->dev, X55_DRIVER);
	if (ret)
		return ret;
	ret = of_changeset_apply(&allow);
	if (!ret && of_device_is_available(ep_node))
		smp_store_release(&phase, 5);
	return ret ?: (READ_ONCE(phase) == 5 ? 0 : -EIO);
}

static int on_pci_event(struct notifier_block *nb, unsigned long action, void *arg)
{
	struct device *dev = arg;
	struct pci_dev *p = to_pci_dev(dev);
	int ret;

	if (pci_domain_nr(p->bus) != 2 || READ_ONCE(fault))
		return NOTIFY_DONE;
#ifdef ALIOTH_GUEST
	if (!p->bus->number && !p->devfn) /* virt GPEX host bridge */
		return NOTIFY_DONE;
#endif
	if (action == BUS_NOTIFY_DEL_DEVICE)
		ret = -ENODEV;
	else if (action == BUS_NOTIFY_ADD_DEVICE)
		ret = prepare_pci(p);
	else
		return NOTIFY_DONE;
	if (ret)
		WRITE_ONCE(fault, ret);
	return NOTIFY_DONE;
}

static struct notifier_block board_notifier = { .notifier_call = on_pci_event };

static bool number(struct device_node *np, const char *name, u32 expected)
{
	u32 value;

	return of_property_count_u32_elems(np, name) == 1 &&
	       !of_property_read_u32(np, name, &value) && value == expected;
}

static int supply(struct device_node *ref, struct device_node *phy, const char *prop,
		  const char *name, u32 voltage)
{
	struct device_node *reg __free(device_node) = of_parse_phandle(ref, prop, 0);

	if (!reg || !reg->phandle || of_property_present(phy, prop) ||
	    of_property_match_string(reg, "regulator-name", name) ||
	    !number(reg, "regulator-min-microvolt", voltage) ||
	    !number(reg, "regulator-max-microvolt", voltage))
		return -EINVAL;
	return of_changeset_add_prop_u32(&prep, phy, prop, reg->phandle);
}

static int gpio_group(struct device_node *pins, const char *name,
		      const char *const *gpios, int count, u32 drive, const char *dir)
{
	struct device_node *n = of_changeset_create_node(&prep, pins, name);

	if (!n)
		return -ENOMEM;
	return of_changeset_add_prop_string_array(&prep, n, "pins", gpios, count) ?:
	       of_changeset_add_prop_string(&prep, n, "function", "gpio") ?:
	       of_changeset_add_prop_u32(&prep, n, "drive-strength", drive) ?:
	       of_changeset_add_prop_bool(&prep, n, "bias-disable") ?:
	       of_changeset_add_prop_bool(&prep, n, dir);
}

static bool pin_ok(struct device_node *group, const char *name, const char *pin)
{
	struct device_node *n __free(device_node) = of_get_child_by_name(group, name);

	return n && !of_property_match_string(n, "pins", pin) &&
	       of_property_count_strings(n, "pins") == 1;
}

static int plan(struct device_node *rc, struct device_node *phy, struct device_node *gic)
{
	struct device_node *pins __free(device_node) = of_find_node_by_path(PINS);
	struct device_node *ref __free(device_node) = of_find_node_by_path(REFERENCE);
	struct device_node *aliases __free(device_node) = of_find_node_by_path("/aliases");
	static const char *const inputs[] = { "gpio1", "gpio3" };
	static const char *const status[] = { "gpio56" };
	static const char *const fatal[] = { "gpio57" };
	const u32 map[] = { 0, gic->phandle, 0, 0x1000 };
	const u32 reg[] = { 0x10000, 0, 0, 0, 0 };
	int ret;

	if (!ref || !aliases || !pins || !pins->phandle ||
	    of_property_present(aliases, "alioth-modem") ||
	    of_get_child_count(pins) != 3 ||
	    !pin_ok(pins, "perst-pins", "gpio85") ||
	    !pin_ok(pins, "clkreq-pins", "gpio86") ||
	    !pin_ok(pins, "wake-pins", "gpio87"))
		return -EINVAL;
#ifndef ALIOTH_GUEST
	if (!number(rc, "pinctrl-0", pins->phandle) || !number(rc, "phys", phy->phandle))
		return -EINVAL;
#endif
	ret = supply(ref, phy, "vdda-phy-supply", "vreg_l5a_0p88", 880000) ?:
	      supply(ref, phy, "vdda-pll-supply", "vreg_l9a_1p2", 1200000) ?:
	      gpio_group(pins, "mdm2ap-pins", inputs, 2, 8, "output-disable") ?:
	      gpio_group(pins, "ap2mdm-status-pins", status, 1, 16, "output-high") ?:
	      gpio_group(pins, "ap2mdm-errfatal-pins", fatal, 1, 16, "output-low") ?:
	      of_changeset_add_prop_u32_array(&prep, rc, "msi-map", map, ARRAY_SIZE(map)) ?:
	      of_changeset_add_prop_bool(&prep, port_node, "aspm-no-l0s");
	if (ret)
		return ret;
	ep_node = of_changeset_create_node(&prep, port_node, "wwan@0");
	if (!ep_node)
		return -ENOMEM;
	return of_changeset_add_prop_string(&prep, ep_node, "status", "disabled") ?:
	       of_changeset_add_prop_u32_array(&prep, ep_node, "reg", reg, ARRAY_SIZE(reg)) ?:
	       of_changeset_add_prop_string(&prep, ep_node, "compatible", ENDPOINT) ?:
	       of_changeset_add_prop_bool(&prep, ep_node, "qcom,flashless") ?:
	       of_changeset_add_prop_bool(&prep, ep_node, "denial,x55-live") ?:
	       of_changeset_add_prop_string(&prep, aliases, "alioth-modem", EP) ?:
	       of_changeset_update_prop_string(&prep, phy, "status", "okay") ?:
	       of_changeset_update_prop_string(&attach, rc, "status", "okay");
}

static bool bound_phy(struct device_node *phy)
{
	struct platform_device *pdev = of_find_device_by_node(phy);
	bool bound = false;

	if (!pdev)
		return false;
	if (device_trylock(&pdev->dev)) {
		bound = device_is_bound(&pdev->dev) &&
			!strcmp(dev_driver_string(&pdev->dev), PHY_DRIVER);
		device_unlock(&pdev->dev);
	}
	platform_device_put(pdev);
	return bound;
}

static int publish(struct device_node *phy)
{
	int i, ret;
	struct device_node *alias __free(device_node) = NULL;

	WRITE_ONCE(phase, 1);
	ret = of_changeset_apply(&prep);
	if (ret)
		return ret;
	alias = of_find_node_by_path("alioth-modem");
	if (alias != ep_node || of_device_is_available(ep_node))
		return -EINVAL;
	for (i = 0; i < 100; i++) {
		if (bound_phy(phy))
			break;
		msleep(20);
	}
	if (i == 100)
		return -ETIMEDOUT;
	WRITE_ONCE(phase, 2);
	ret = of_changeset_update_prop_string(&allow, ep_node, "status", "okay") ?:
	      bus_register_notifier(&pci_bus_type, &board_notifier);
	if (ret)
		return ret;
	WRITE_ONCE(phase, 3);
	return of_changeset_apply(&attach);
}

static int __init alioth_board_init(void)
{
	struct device_node *rc __free(device_node) = of_find_node_by_path(RC);
	struct device_node *phy __free(device_node) = of_find_node_by_path(PHY);
	struct device_node *gic __free(device_node) = of_find_node_by_path(GIC);
	struct device_node *chosen __free(device_node) = of_find_node_by_path("/chosen");
	struct resource r;
	int ret;

	if (!enable || phase || fault || vectors || !of_machine_is_compatible(MACHINE) ||
	    !rc || !phy || !gic || !chosen || of_property_present(chosen, "denial,x55-boot") ||
	    !of_device_is_compatible(rc, HOST_COMPAT) ||
	    !of_device_is_compatible(phy, PHY_COMPAT) ||
	    !of_device_is_compatible(gic, "arm,gic-v3") || !gic->phandle ||
	    of_address_to_resource(gic, 0, &r) || r.start != GICD_BASE ||
	    resource_size(&r) != SZ_64K || !number(rc, "linux,pci-domain", 2) ||
	    of_property_match_string(rc, "status", "disabled") ||
	    of_property_match_string(phy, "status", "disabled") ||
	    of_node_check_flag(rc, OF_POPULATED) || of_node_check_flag(phy, OF_POPULATED) ||
	    of_property_present(gic, "msi-controller") ||
	    of_property_present(gic, "mbi-ranges") || of_property_present(gic, "mbi-alias") ||
	    of_property_present(rc, "msi-map") || of_property_present(rc, "msi-parent") ||
	    !of_property_present(rc, "iommu-map") || pci_find_bus(2, 0))
		return -ENODEV;
#ifndef ALIOTH_GUEST
	if (!of_machine_is_compatible("qcom,sm8250"))
		return -ENODEV;
#endif
	port_node = of_find_node_by_path(PORT);
	if (!port_node || of_get_child_count(port_node) || !of_device_is_available(port_node) ||
	    of_property_present(port_node, "aspm-no-l0s")) {
		of_node_put(port_node);
		return -EINVAL;
	}
	of_changeset_init(&prep);
	of_changeset_init(&attach);
	of_changeset_init(&allow);
	ret = plan(rc, phy, gic) ?: setup_mbi(gic);
	if (ret) {
		of_changeset_destroy(&prep);
		of_changeset_destroy(&attach);
		of_node_put(port_node);
		return ret;
	}

	/* From here the domain can be referenced by the kernel. Never unload
	 * its implementation, even after a partial or deferred probe.
	 */
	ret = publish(phy);
	if (ret)
		WRITE_ONCE(fault, ret);
	return 0;
}

#ifndef ALIOTH_GUEST
module_init(alioth_board_init);
MODULE_DESCRIPTION("Xiaomi alioth PCIe2 activation for one power4 boot");
MODULE_LICENSE("GPL");
#endif
