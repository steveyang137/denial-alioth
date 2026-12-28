/* SPDX-License-Identifier: GPL-2.0-only */
/* This is also compiled by the bus-free selector tests. */
static const struct pci_device_id alioth_x55_ids[] = {
	{ PCI_DEVICE_SUB(PCI_VENDOR_ID_QCOM, 0x0306, PCI_VENDOR_ID_QCOM, 0x010c) },
	{ }
};

static bool alioth_endpoint(struct device_node *np)
{
	static const char expected[] = "/soc@0/pcie@1c10000/pcie@0/wwan@0";
	struct device_node *aliases = of_find_node_by_path("/aliases");
	struct device_node *target;
	const char *path;
	int len;
	bool exact;

	if (!aliases)
		return false;
	/* Require the complete, single NUL-terminated alias before resolving it. */
	path = of_get_property(aliases, "alioth-modem", &len);
	exact = path && len == sizeof(expected) && !memcmp(path, expected, sizeof(expected));
	of_node_put(aliases);
	if (!exact)
		return false;
	target = of_find_node_by_path("alioth-modem");
	exact = target && target == np;
	of_node_put(target);
	return exact;
}

static bool alioth_flag(struct device_node *np, const char *name)
{
	int len;

	return of_find_property(np, name, &len) && !len;
}

static const struct mhi_pci_dev_info *
mhi_pci_get_dev_info(struct pci_dev *pdev, const struct pci_device_id *id)
{
	struct device_node *np = pdev->dev.of_node;
	struct pci_dev *port = pdev->bus->self;
	struct device_node *parent;
	u32 reg[5];
	bool wired;

	/* A dynamic ID or driver override cannot substitute for the built-in ID. */
	if (!alioth_sdx55m || id != &alioth_x55_ids[0] ||
	    !of_machine_is_compatible("xiaomi,alioth") || pdev->is_virtfn ||
	    pdev->vendor != PCI_VENDOR_ID_QCOM || pdev->device != 0x0306 ||
	    pdev->subsystem_vendor != PCI_VENDOR_ID_QCOM ||
	    pdev->subsystem_device != 0x010c || pci_domain_nr(pdev->bus) != 2 ||
	    pdev->bus->number != 1 || pdev->devfn != PCI_DEVFN(0, 0))
		return NULL;

	if (!np || !port || !of_device_is_available(np) || !alioth_endpoint(np) ||
	    !of_device_is_compatible(np, "pci17cb,0306") ||
	    !alioth_flag(np, "qcom,flashless") ||
	    of_property_count_u32_elems(np, "reg") != ARRAY_SIZE(reg) ||
	    of_property_read_u32_array(np, "reg", reg, ARRAY_SIZE(reg)) ||
	    reg[0] != 0x10000 || reg[1] || reg[2] || reg[3] || reg[4])
		return NULL;

	parent = of_get_parent(np);
	wired = parent && port->dev.of_node == parent &&
		of_device_is_available(parent) && alioth_flag(parent, "aspm-no-l0s");
	of_node_put(parent);
	return wired ? &mhi_qcom_sdx55m_info : NULL;
}
