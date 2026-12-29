/* SPDX-License-Identifier: GPL-2.0 */
/*
 * Based on the Linux 7.2 GICv3 MBI driver, Copyright (C) 2018 ARM Limited,
 * Marc Zyngier. Register a PCI-only parent for the board's X55 port. The
 * built-in MBI probe only runs at early boot. Leave wired IRQs, platform
 * MSI and the WLAN controller's domain alone.
 */
#include <linux/dma-mapping.h>
#include <linux/iommu.h>
#include <linux/irq.h>
#include <linux/irqchip/arm-gic-v3.h>
#include <linux/irqchip/irq-msi-lib.h>
#include <linux/irqdomain.h>
#include <linux/msi.h>

#define MBI_COUNT 32
#define MSI_DOORBELL (MBI_FRAME + GICD_SETSPI_NSR)
static struct irq_domain *x55_domain;
static DEFINE_MUTEX(x55_alloc_lock);
static DECLARE_BITMAP(x55_used, MBI_COUNT);
static unsigned int vectors;
module_param(vectors, uint, 0400);
MODULE_PARM_DESC(vectors, "Allocated modem MSI vectors, excluding root port");

struct x55_block {
	struct device *dev;
	unsigned int first, size, remaining;
	dma_addr_t doorbell;
};

static struct irq_chip x55_chip = {
	.name = "alioth-mbi",
	.irq_mask = irq_chip_mask_parent,
	.irq_unmask = irq_chip_unmask_parent,
	.irq_eoi = irq_chip_eoi_parent,
	.irq_set_type = irq_chip_set_type_parent,
	.irq_set_affinity = irq_chip_set_affinity_parent,
};

static bool x55_msi_target(struct device *dev)
{
	struct pci_dev *p;

	if (!dev || !dev_is_pci(dev))
		return false;
	p = to_pci_dev(dev);
	if (pci_domain_nr(p->bus) != 2)
		return false;
	return (dev->of_node == port_node && p->bus->number == 0 && p->devfn == RP_DEVFN) ||
	       (dev->of_node == ep_node && p->bus->number == 1 && !p->devfn &&
		p->bus->self && p->bus->self->dev.of_node == port_node &&
		known_endpoint(p));
}

static void release_block(struct x55_block *b)
{
	dma_unmap_resource(b->dev, b->doorbell, sizeof(u32), DMA_FROM_DEVICE, 0);
	bitmap_release_region(x55_used, b->first, get_count_order(b->size));
	kfree(b);
}

/* Request the write-only MSI resource in the device's translated DMA
 * domain. No raw GIC access or physical address fallback.
 */
static int x55_msi_alloc(struct irq_domain *d, unsigned int virq,
			 unsigned int count, void *args)
{
	msi_alloc_info_t *info = args;
	struct irq_fwspec spec = {
		.fwnode = d->parent->fwnode, .param_count = 3,
		.param = { 0, 0, IRQ_TYPE_EDGE_RISING },
	};
	struct iommu_domain *translation;
	struct x55_block *b;
	struct device *dev;
	struct irq_data *irq;
	unsigned int i;
	int first, ret;

	if (!info || !info->desc || !count || count > MBI_COUNT)
		return -EINVAL;
	dev = msi_desc_to_dev(info->desc);
	if (!x55_msi_target(dev))
		return -ENODEV;
	translation = iommu_get_domain_for_dev(dev);
	if (!translation || translation->type != IOMMU_DOMAIN_DMA ||
	    !dev->dma_mask || !*dev->dma_mask)
		return -ENODEV;

	guard(mutex)(&x55_alloc_lock);
	b = kzalloc(sizeof(*b), GFP_KERNEL);
	if (!b)
		return -ENOMEM;
	first = bitmap_find_free_region(x55_used, MBI_COUNT, get_count_order(count));
	if (first < 0) {
		kfree(b);
		return first;
	}
	b->dev = dev;
	b->first = first;
	b->size = count;
	b->remaining = count;
	b->doorbell = dma_map_resource(dev, MSI_DOORBELL, sizeof(u32), DMA_FROM_DEVICE, 0);
	if (dma_mapping_error(dev, b->doorbell)) {
		bitmap_release_region(x55_used, first, get_count_order(count));
		kfree(b);
		return -ENOMEM;
	}
	if (upper_32_bits(b->doorbell) ||
	    (b->doorbell & ~PAGE_MASK) != GICD_SETSPI_NSR ||
	    iommu_iova_to_phys(translation, b->doorbell) != MSI_DOORBELL) {
		ret = -ERANGE;
		goto fail;
	}
	for (i = 0; i < count; i++) {
		if (irq_find_mapping(d->parent, MBI_FIRST + first + i)) {
			ret = -EBUSY;
			goto fail;
		}
	}
	spec.param[1] = MBI_FIRST + first - 32;
	ret = irq_domain_alloc_irqs_parent(d, virq, count, &spec);
	if (ret)
		goto fail;
	for (i = 0; i < count; i++) {
		irq = irq_domain_get_irq_data(d->parent, virq + i);
		if (!irq || irq->hwirq != MBI_FIRST + first + i ||
		    !irq->chip || !irq->chip->irq_set_type) {
			ret = -EINVAL;
			goto undo;
		}
		ret = irq->chip->irq_set_type(irq, IRQ_TYPE_EDGE_RISING);
		if (ret)
			goto undo;
	}
	for (i = 0; i < count; i++)
		irq_domain_set_hwirq_and_chip(d, virq + i, MBI_FIRST + first + i,
					      &x55_chip, b);
	msi_desc_set_iommu_msi_iova(info->desc, b->doorbell, PAGE_SHIFT);
	if (dev->of_node == ep_node)
		WRITE_ONCE(vectors, vectors + count);
	return 0;
undo:
	irq_domain_free_irqs_parent(d, virq, count);
fail:
	release_block(b);
	return ret;
}

static void x55_msi_free(struct irq_domain *d, unsigned int virq, unsigned int count)
{
	struct irq_data *irq = irq_domain_get_irq_data(d, virq);
	struct x55_block *b = irq_data_get_irq_chip_data(irq);

	guard(mutex)(&x55_alloc_lock);
	irq_domain_free_irqs_parent(d, virq, count);
	if (b->dev->of_node == ep_node)
		WRITE_ONCE(vectors, vectors - count);
	/* The hierarchy releases individual vectors even for a single
	 * multi-message allocation. Keep its shared mapping until the last.
	 */
	b->remaining -= count;
	if (!b->remaining)
		release_block(b);
}

static void x55_compose(struct irq_data *irq, struct msi_msg *msg)
{
	msg->data = irq->parent_data->hwirq;
	msi_msg_set_addr(irq_data_get_msi_desc(irq), msg, MSI_DOORBELL);
}

static bool x55_setup_msi(struct device *dev, struct irq_domain *d,
			  struct irq_domain *parent, struct msi_domain_info *info)
{
	if (!x55_msi_target(dev) ||
	    (info->bus_token != DOMAIN_BUS_PCI_DEVICE_MSI &&
	     info->bus_token != DOMAIN_BUS_PCI_DEVICE_MSIX) ||
	    !msi_lib_init_dev_msi_info(dev, d, parent, info))
		return false;
	info->chip->irq_compose_msi_msg = x55_compose;
	return true;
}

static const struct irq_domain_ops x55_domain_ops = {
	.select = msi_lib_irq_domain_select,
	.alloc = x55_msi_alloc,
	.free = x55_msi_free,
};

static const struct msi_parent_ops x55_parent_ops = {
	.supported_flags = MSI_GENERIC_FLAGS_MASK | MSI_FLAG_PCI_MSIX | MSI_FLAG_MULTI_PCI_MSI,
	.required_flags = MSI_FLAG_USE_DEF_DOM_OPS | MSI_FLAG_USE_DEF_CHIP_OPS |
			  MSI_FLAG_PCI_MSI_MASK_PARENT,
	.chip_flags = MSI_CHIP_FLAG_SET_EOI,
	.bus_select_token = DOMAIN_BUS_NEXUS,
	.bus_select_mask = MATCH_PCI_MSI,
	.prefix = "K40-MBI-",
	.init_dev_msi_info = x55_setup_msi,
};

static int setup_mbi(struct device_node *gic)
{
	struct irq_domain *parent = irq_find_matching_host(gic, DOMAIN_BUS_WIRED);
	struct irq_domain_info info = {
		.fwnode = of_fwnode_handle(gic),
		.ops = &x55_domain_ops,
		.parent = parent,
	};
	int i;

	if (!parent || !pci_msi_enabled() ||
	    irq_find_matching_host(gic, DOMAIN_BUS_PCI_MSI))
		return -ENODEV;
	for (i = 0; i < MBI_COUNT; i++)
		if (irq_find_mapping(parent, MBI_FIRST + i))
			return -EBUSY;
	x55_domain = msi_create_parent_irq_domain(&info, &x55_parent_ops);
	return x55_domain ? 0 : -ENOMEM;
}
