// SPDX-License-Identifier: GPL-2.0-only
/* QEMU only. No MHI or firmware. Exercises the same OF/PCI and IRQ code
 * on a GPEX root port, SMMUv3 and a synthetic xHCI function. No transfers.
 */
#include <linux/completion.h>
#include <linux/interrupt.h>
#include <linux/pci.h>
#define ALIOTH_GUEST
#define MACHINE "linux,dummy-virt"
#define RC "/pcie@10000000"
#define PORT RC "/pcie@1"
#define PHY "/virtual-phy"
#define REFERENCE "/providers/reference"
#define PINS "/providers/pcie2-default-state"
#define GIC "/intc@8000000"
#define HOST_COMPAT "pci-host-ecam-generic"
#define PHY_COMPAT "test,live-phy"
#define PHY_DRIVER "live-virtual-phy"
#define ENDPOINT "pci1b36,d"
#define RP_DEVFN 8
#define GICD_BASE 0x8000000ULL
#define MBI_FRAME GICD_BASE
#define MBI_FIRST 192

static bool known_endpoint(const struct pci_dev *p)
{
	return p->vendor == 0x1b36 && p->device == 0x000d;
}

#include "board.c"

static int fixture_phy(struct platform_device *p)
{
	struct device_node *phy = p->dev.of_node;
	struct device_node *state __free(device_node) = of_find_node_by_path(PINS);

	if (!state || of_get_child_count(state) != 6 ||
	    !number(phy, "vdda-phy-supply", 0x8901) ||
	    !number(phy, "vdda-pll-supply", 0x8902))
		return -EINVAL;
	return 0;
}

static const struct of_device_id fixture_of[] = { { .compatible = PHY_COMPAT }, { } };
static struct platform_driver mock_phy = {
	.driver = { .name = PHY_DRIVER, .of_match_table = fixture_of },
	.probe = fixture_phy,
};

static unsigned int routed;
module_param(routed, uint, 0400);
MODULE_PARM_DESC(routed, "Verified guest GIC pending IRQs, not endpoint MSI writes");

struct guest_irq {
	struct completion done;
	atomic_t hits;
	int virq;
};

static irqreturn_t guest_handler(int irq, void *arg)
{
	struct guest_irq *line = arg;

	if (irq != line->virq)
		return IRQ_NONE;
	atomic_inc(&line->hits);
	complete(&line->done);
	return IRQ_HANDLED;
}

/* The pinned virt GICv3 advertises GICD_TYPER.MBIS=0. Exercise delivery
 * through its pending bits, not a SETSPI write from the xHCI device.
 * Keep all four handlers installed so a wrong or duplicate IRQ fails.
 */
static int exercise_routes(struct pci_dev *p)
{
	struct guest_irq lines[4];
	int registered = 0, i, ret;

	for (i = 0; i < ARRAY_SIZE(lines); i++) {
		struct guest_irq *line = &lines[i];

		init_completion(&line->done);
		atomic_set(&line->hits, 0);
		line->virq = pci_irq_vector(p, i);
		if (line->virq <= 0) {
			ret = -EINVAL;
			goto out;
		}
		ret = request_irq(line->virq, guest_handler, IRQF_NO_THREAD,
				  "guest-gic-route", line);
		if (ret)
			goto out;
		registered++;
	}
	for (i = 0; i < registered; i++) {
		struct guest_irq *line = &lines[i];

		if (atomic_read(&line->hits)) {
			ret = -EIO;
			goto out;
		}
		ret = irq_set_irqchip_state(line->virq, IRQCHIP_STATE_PENDING, true);
		if (ret)
			goto out;
		if (!wait_for_completion_timeout(&line->done, msecs_to_jiffies(1000))) {
			ret = -ETIMEDOUT;
			goto out;
		}
	}
out:
	while (registered) {
		struct guest_irq *line = &lines[--registered];

		free_irq(line->virq, line);
		if (!ret && atomic_read(&line->hits) != 1)
			ret = -EIO;
	}
	if (ret)
		return ret;
	routed = ARRAY_SIZE(lines);
	pr_info("PASS guest GIC routed four IRQs, mode=%s, source=pending\n",
		p->msix_enabled ? "msix" : "msi");
	return 0;
}

static int collect_irqs(struct pci_dev *p, const struct pci_device_id *id)
{
	int i, nr, ret;

	if (!alioth_x55_ready(p) || pcim_enable_device(p) ||
	    dma_set_mask_and_coherent(&p->dev, DMA_BIT_MASK(32)))
		return -ENODEV;
	nr = pci_alloc_irq_vectors(p, 4, 4, PCI_IRQ_MSIX | PCI_IRQ_MSI);
	if (!alioth_x55_irqs_ready(p, nr)) {
		pr_err("guest: unexpected vector allocation %d %u\n", nr, vectors);
		return -EINVAL;
	}
	for (i = 0; i < nr; i++) {
		struct msi_msg msg;
		struct irq_data *data;
		struct x55_block *b;

		ret = pci_irq_vector(p, i);
		data = irq_domain_get_irq_data(x55_domain, ret);
		b = irq_data_get_irq_chip_data(data);
		get_cached_msi_msg(ret, &msg);
		if (msg.address_hi || msg.address_lo != b->doorbell ||
		    msg.data != MBI_FIRST + b->first ||
		    data->hwirq != msg.data + (p->msix_enabled ? 0 : i))
			return -EIO;
	}
	pr_info("PASS allocated four translated guest MSI vectors, mode=%s\n",
		p->msix_enabled ? "msix" : "msi");
	return exercise_routes(p);
}

static const struct pci_device_id fixture_ids[] = { { PCI_DEVICE(0x1b36, 0x000d) }, { } };
static struct pci_driver fixture_driver = {
	.name = X55_DRIVER, .id_table = fixture_ids, .probe = collect_irqs,
	.driver.probe_type = PROBE_FORCE_SYNCHRONOUS,
};

static unsigned int same_id_checks;
module_param(same_id_checks, uint, 0400);
MODULE_PARM_DESC(same_id_checks, "Completed same-ID driver exclusion checks");

/* Accept the function if ever called. The override must keep PCI from
 * reaching this probe, even when the dedicated driver is absent.
 */
static atomic_t generic_probes = ATOMIC_INIT(0);

static int generic_claim(struct pci_dev *p, const struct pci_device_id *id)
{
	atomic_inc(&generic_probes);
	return 0;
}

static struct pci_driver generic_driver = {
	.name = "guest-same-id-generic", .id_table = fixture_ids, .probe = generic_claim,
	.driver.probe_type = PROBE_FORCE_SYNCHRONOUS,
};

static bool expected_binding(struct pci_dev *p, struct pci_driver *expected)
{
	bool matches;

	device_lock(&p->dev);
	matches = !atomic_read(&generic_probes) && p->driver == expected &&
		  p->dev.driver == (expected ? &expected->driver : NULL) &&
		  device_is_bound(&p->dev) == !!expected;
	device_unlock(&p->dev);
	return matches;
}

static int exercise_drivers(void)
{
	struct pci_dev *p __free(pci_dev_put) = pci_get_domain_bus_and_slot(2, 1, 0);
	DECLARE_BITMAP(port_irqs, MBI_COUNT);
	bool dedicated;
	int ret;

	if (!p || pci_match_id(generic_driver.id_table, p) != &fixture_ids[0])
		return -ENODEV;
	ret = pci_register_driver(&generic_driver);
	if (ret)
		return ret;
	ret = -EBUSY;
	if (!expected_binding(p, NULL))
		goto out;
	same_id_checks++;
	pr_info("PASS guest same-ID generic unbound before dedicated probe\n");

	bitmap_copy(port_irqs, x55_used, MBI_COUNT);
	ret = pci_register_driver(&fixture_driver);
	if (ret)
		goto out;
	dedicated = expected_binding(p, &fixture_driver) && routed == 4;
	pci_unregister_driver(&fixture_driver);
	ret = -EIO;
	if (!dedicated || vectors || !bitmap_equal(x55_used, port_irqs, MBI_COUNT))
		goto out;
	pr_info("PASS guest MSI released\n");

	/* Unregister does not guarantee another match attempt. Explicitly
	 * offer the now idle endpoint to the still registered competitor.
	 */
	ret = driver_attach(&generic_driver.driver);
	if (ret)
		goto out;
	if (!expected_binding(p, NULL)) {
		ret = -EBUSY;
		goto out;
	}
	same_id_checks++;
	pr_info("PASS guest same-ID generic unbound after dedicated removal\n");
out:
	pci_unregister_driver(&generic_driver);
	return ret;
}

static int __init guest_init(void)
{
	int ret;

	if (!of_machine_is_compatible(MACHINE) || routed || same_id_checks)
		return -ENODEV;
	ret = platform_driver_register(&mock_phy);
	if (ret)
		return ret;
	ret = alioth_board_init();
	if (ret) {
		platform_driver_unregister(&mock_phy);
		return ret;
	}
	if (phase == 5 && !fault) {
		ret = exercise_drivers();
		if (ret)
			pr_err("guest: driver checks failed: %d, generic probes=%d\n",
			       ret, atomic_read(&generic_probes));
	}
	pr_info("guest: phase=%u fault=%d vectors=%u\n", phase, fault, vectors);
	return 0;
}

module_init(guest_init);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Diskless QEMU virt exercise for dynamic PCI and MBI");
