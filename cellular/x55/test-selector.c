// SPDX-License-Identifier: GPL-2.0-only
/* No PCI access. Exercise the driver's selector with in-memory PCI and DT data. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define PCI_VENDOR_ID_QCOM 0x17cb
#define PCI_DEVFN(s, f) (((s) << 3) | (f))
#define PCI_DEVICE_SUB(v, d, sv, sd) (v), (d), (sv), (sd)
typedef uint32_t u32;
struct device_node {
    bool available, compatible;
    int length, cells;
    u32 reg[5];
    struct device_node *parent;
    unsigned int refs;
};
struct pci_bus { int domain, number; struct pci_dev *self; };
struct pci_dev {
    struct pci_bus *bus;
    struct { struct device_node *of_node; } dev;
    unsigned int vendor, device, subsystem_vendor, subsystem_device, devfn;
    bool is_virtfn;
};
struct pci_device_id { unsigned int v, d, sv, sd; };
struct mhi_pci_dev_info { int unused; };
static const struct mhi_pci_dev_info mhi_qcom_sdx55m_info;
static bool alioth_sdx55m, board, read_error;
static struct device_node *alias, *aliases;
static const char canonical[] = "/soc@0/pcie@1c10000/pcie@0/wwan@0";
static const char *alias_path = canonical;
static int alias_size = sizeof(canonical);

static int pci_domain_nr(struct pci_bus *bus) { return bus->domain; }
static bool of_machine_is_compatible(const char *name)
{
    assert(!strcmp(name, "xiaomi,alioth"));
    return board;
}

static struct device_node *take(struct device_node *np)
{
    if (np)
        np->refs++;
    return np;
}

static struct device_node *of_find_node_by_path(const char *name)
{
    if (!strcmp(name, "alioth-modem"))
        return take(alias);
    assert(!strcmp(name, "/aliases"));
    return take(aliases);
}

static const void *of_get_property(struct device_node *np, const char *name, int *len)
{
    assert(np == aliases && !strcmp(name, "alioth-modem"));
    *len = alias_size;
    return alias_path;
}

static void of_node_put(struct device_node *np)
{
    if (np) {
        assert(np->refs);
        np->refs--;
    }
}

static struct device_node *of_get_parent(struct device_node *np) { return take(np->parent); }
static bool of_device_is_available(struct device_node *np) { return np->available; }
static bool of_device_is_compatible(struct device_node *np, const char *name)
{
    assert(!strcmp(name, "pci17cb,0306"));
    return np->compatible;
}

static struct device_node *of_find_property(struct device_node *np, const char *key, int *len)
{
    assert(!strcmp(key, np->compatible ? "qcom,flashless" : "aspm-no-l0s"));
    *len = np->length;
    return *len < 0 ? NULL : np;
}

static int of_property_count_u32_elems(struct device_node *np, const char *key)
{
    assert(!strcmp(key, "reg"));
    return np->cells;
}

static int of_property_read_u32_array(struct device_node *np, const char *key, u32 *reg, size_t n)
{
    assert(!strcmp(key, "reg") && n == ARRAY_SIZE(np->reg));
    if (read_error)
        return -1;
    memcpy(reg, np->reg, sizeof(np->reg));
    return 0;
}

#include "selector.h"

void test_selector(void)
{
    struct device_node root = { .available = true }, other = {0}, names = {0};
    struct device_node ep = { .available = true, .compatible = true,
        .reg = {0x10000}, .cells = 5, .parent = &root };
    struct pci_dev port = { .dev.of_node = &root };
    struct pci_bus bus = { 2, 1, &port };
    struct pci_dev p = { &bus, { &ep }, 0x17cb, 0x0306, 0x17cb, 0x010c, 0, false };
    const struct pci_device_id *id = alioth_x55_ids;
    struct pci_device_id duplicate = *id;
    unsigned int negatives = 0;
    aliases = &names;
    assert(ARRAY_SIZE(alioth_x55_ids) == 2 && !alioth_x55_ids[1].v);
    assert(id->v == p.vendor && id->d == p.device && id->sv == p.subsystem_vendor &&
           id->sd == p.subsystem_device);
    /* Change one or several conditions. Exactly the all-good vector qualifies. */
    for (unsigned int bits = 0; bits < 65536; ++bits) {
        alioth_sdx55m = !(bits & 1);
        board = !(bits & 2);
        p.vendor = bits & 4 ? 0x1c5d : 0x17cb;
        p.device = bits & 8 ? 0x1101 : 0x0306;
        p.subsystem_vendor = bits & 16 ? 0x18d7 : 0x17cb;
        p.subsystem_device = bits & 32 ? 0x0200 : 0x010c;
        bus.domain = bits & 64 ? 0 : 2;
        bus.number = bits & 128 ? 2 : 1;
        p.devfn = bits & 256 ? 1 : 0;
        p.is_virtfn = bits & 512;
        alias = bits & 1024 ? &other : &ep;
        alias_path = bits & 2048 ? "/soc@0/pcie@1c00000/pcie@0/wwan@0" : canonical;
        ep.available = !(bits & 4096);
        ep.compatible = !(bits & 8192);
        ep.length = bits & 16384 ? -1 : 0;
        root.length = bits & 32768 ? -1 : 0;
        assert(mhi_pci_get_dev_info(&p, id) == (bits ? NULL : &mhi_qcom_sdx55m_info));
        assert(!root.refs && !ep.refs && !other.refs && !names.refs);
        if (bits)
            continue;
#define REJECT(field, value) do { \
        __auto_type saved = (field); (field) = (value); \
        assert(!mhi_pci_get_dev_info(&p, id)); \
        assert(!root.refs && !ep.refs && !other.refs && !names.refs); \
        (field) = saved; \
        negatives++; \
    } while (0)
        REJECT(id, NULL);
        REJECT(id, &duplicate);
        REJECT(bus.self, NULL);
        REJECT(p.devfn, PCI_DEVFN(1, 0));
        REJECT(p.dev.of_node, NULL);
        REJECT(port.dev.of_node, &other);
        REJECT(alias, NULL);
        REJECT(aliases, NULL);
        REJECT(alias_path, NULL);
        REJECT(alias_path, "/soc@0/pcie@1c10000/pcie@0/wwan@1");
        REJECT(alias_path, "/soc@0/pcie@1c10000/pcie@0/wwan@0:");
        REJECT(alias_size, sizeof(canonical) - 1);
        REJECT(alias_size, sizeof(canonical) + 1);
        REJECT(read_error, true);
        REJECT(ep.cells, 4);
        REJECT(ep.cells, 6);
        REJECT(ep.length, 4);
        REJECT(ep.parent, NULL);
        REJECT(root.length, 4);
        REJECT(root.available, false);
        for (unsigned int i = 0; i < ARRAY_SIZE(ep.reg); i++)
            REJECT(ep.reg[i], 1);
#undef REJECT
    }
    printf("PASS selector 65536 combinations, %u single changes\n", negatives);
}

#ifdef STANDALONE
int main(void)
{
    test_selector();
    return 0;
}
#endif
