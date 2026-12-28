/* SPDX-License-Identifier: GPL-2.0-only */
/* Link capabilities are synthetic. Control writes use the actual 7.2 policy. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint16_t u16;
typedef uint32_t u32;
#define PCI_EXP_LNKCTL 0x10
#define PCI_EXP_LNKCTL_ASPMC 3
#define PCI_EXP_LNKCTL_ASPM_L0S 1
#define PCI_EXP_LNKCTL_ASPM_L1 2
#define PCIE_LINK_STATE_L0S_UP 1
#define PCIE_LINK_STATE_L0S_DW 2
#define PCIE_LINK_STATE_L0S 3
#define PCIE_LINK_STATE_L1 4
#define PCIE_LINK_STATE_ASPM_ALL 127
#define PCI_EXP_TYPE_ENDPOINT 0
#define PCI_EXP_TYPE_LEG_END 1
#define FIELD_GET(mask, value) ((value) & (mask))
#define of_have_populated_dt() true
#define pci_info(pdev, ...) ((void)(pdev))
#define pcie_aspm_configure_common_clock(link) ((void)(link))
#define pcie_aspm_check_latency(dev) ((void)(dev))
#define pci_pcie_type(dev) PCI_EXP_TYPE_ENDPOINT
#define list_for_each_entry(dev, bus, field) for ((dev) = *(bus); dev; dev = NULL)

struct pci_bus { struct pci_dev *devices; };
struct pci_dev {
    struct { bool of_node; } dev;
    struct pci_bus *subordinate;
    bool aspm_l0s_support, aspm_l1_support;
    u16 ctl;
};
struct pcie_link_state {
    struct pci_dev *downstream, *pdev;
    u32 aspm_support, aspm_enabled, aspm_disable, aspm_default, aspm_capable;
};
#if PATCHED
static inline bool of_property_read_bool(bool property, const char *key)
{
    assert(!strcmp(key, "aspm-no-l0s"));
    return property;
}
#endif
static unsigned writes;
static bool suppress_l0s;

static void pcie_capability_read_word(struct pci_dev *dev, int reg, u16 *word)
{
    assert(reg == PCI_EXP_LNKCTL);
    *word = dev->ctl;
}
static void pcie_capability_write_word(struct pci_dev *dev, int reg, u16 word)
{
    assert(reg == PCI_EXP_LNKCTL);
    assert(!suppress_l0s || !(word & PCI_EXP_LNKCTL_ASPM_L0S));
    assert((word & ~PCI_EXP_LNKCTL_ASPMC) == (dev->ctl & ~PCI_EXP_LNKCTL_ASPMC));
    writes++;
    dev->ctl = word;
}
static void aspm_l1ss_init(struct pcie_link_state *link)
{
    assert(!((link->pdev->ctl | link->downstream->ctl) & PCI_EXP_LNKCTL_ASPMC));
}
#include "policy.inc"

int main(void)
{
    unsigned cases = 0;
    for (unsigned options = 0; options < 512; options++) {
        bool marked = options & 256;
        struct pci_dev child = { .aspm_l0s_support = options & 16,
            .aspm_l1_support = options & 32, .ctl = 0x1040 | (options & 3) };
        struct pci_bus bus = { &child };
        struct pci_dev parent = { .dev.of_node = marked, .subordinate = &bus,
            .aspm_l0s_support = options & 64, .aspm_l1_support = options & 128,
            .ctl = 0x2080 | ((options >> 2) & 3) };
        struct pcie_link_state link = { .pdev = &parent, .downstream = &child };
        bool l0s = parent.aspm_l0s_support && child.aspm_l0s_support;
        bool l1 = parent.aspm_l1_support && child.aspm_l1_support;
        writes = 0;
        suppress_l0s = marked && PATCHED && (l0s || l1);
        u16 mask = suppress_l0s ? 0xfffe : 0xffff;
        u16 p = parent.ctl & mask, c = child.ctl & mask;
        unsigned expected_writes = 0;
        if ((l0s || l1) && ((parent.ctl | child.ctl) & PCI_EXP_LNKCTL_ASPMC))
            expected_writes = ((p | c) & PCI_EXP_LNKCTL_ASPMC) ? 4 : 2;
        pcie_aspm_cap_init(&link, 0);
        assert(writes == expected_writes);
        assert(parent.ctl == p && child.ctl == c);
        u32 support = (l1 ? 4 : 0) | (l0s && !(PATCHED && marked) ? 3 : 0);
        u32 enabled = (l0s || l1) ? ((c & 1) | ((p & 1) << 1) | ((p & c & 2) << 1)) : 0;
        assert(link.aspm_support == support && link.aspm_capable == support);
        assert(link.aspm_enabled == enabled && link.aspm_default == (enabled | support));
        cases++;
    }
    printf("ASPM %u cases patched=%d\n", cases, PATCHED);
}
