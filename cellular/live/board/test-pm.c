// SPDX-License-Identifier: GPL-2.0-only
/* Repeat the generated daily PM, status and removal callbacks in memory. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

typedef uint16_t u16;
typedef int atomic_t;
#define ATOMIC_INIT(v) (v)
#define atomic_set(p, v) (*(p) = (v))
#define atomic_read(p) (*(p))
#define WRITE_ONCE(x, v) ((x) = (v))
#define fallthrough __attribute__((fallthrough))
enum { PCI_D0, PCI_D3hot, PCI_COMMAND, PCI_COMMAND_MEMORY, MHI_EE_AMSS,
       MHI_STATE_M3, MHI_STATE_M0, MHI_STATE_RESET };
enum mhi_callback { MHI_CB_EE_MISSION_MODE, MHI_CB_EE_RDDM,
                    MHI_CB_SYS_ERROR, MHI_CB_FATAL_ERROR };
struct mhi_controller { int ee, state; const char *fw_image; };
struct device { struct mhi_controller *data; };
struct pci_dev { struct device dev; int current_state; };
struct dev_pm_ops {
    int (*suspend)(struct device *);
    int (*resume)(struct device *);
    int (*freeze)(struct device *);
    int (*poweroff)(struct device *);
};
#define to_pci_dev(d) ((struct pci_dev *)(d))
#define pci_get_drvdata(p) ((p)->dev.data)
#define pci_set_drvdata(p, v) ((p)->dev.data = (v))
#define dev_get_drvdata(d) ((d)->data)

static struct pci_dev pci;
static struct mhi_controller link;
static bool present, master, graceful, ready;
static int saved, waking, aborted, down, released, unregisters, enabled_dma;
static int suspend_result, resume_result, save_result;
static u16 command;

static int atomic_cmpxchg(int *ptr, int old, int replacement)
{
    int value = *ptr;
    if (old == value)
        *ptr = replacement;
    return value;
}

static bool pci_is_enabled(struct pci_dev *p) { return true; }
static bool pci_device_is_present(struct pci_dev *p) { return present; }
static int pci_read_config_word(struct pci_dev *p, int reg, u16 *out)
{
    assert(present && reg == PCI_COMMAND);
    *out = command;
    return 0;
}
static void pci_clear_master(struct pci_dev *p)
{
    assert(present);
    master = false;
}
static void pci_set_master(struct pci_dev *p)
{
    assert(present && !master && link.state == MHI_STATE_M3 && link.ee == MHI_EE_AMSS);
    master = true;
    enabled_dma++;
}
static int pci_save_state(struct pci_dev *p)
{
    assert(!master && link.state == MHI_STATE_M3 && p->current_state == PCI_D0);
    saved++;
    return save_result;
}
static void pci_set_power_state(struct pci_dev *p, int state)
{
    assert(present && !p->dev.data && !master && state == PCI_D3hot);
    p->current_state = state;
}
static void alioth_sahara_abort(void) { aborted++; }
static int mhi_get_mhi_state(struct mhi_controller *m)
{
    assert(present && command == PCI_COMMAND_MEMORY && !master);
    return m->state;
}
static int mhi_get_exec_env(struct mhi_controller *m)
{
    assert(present && command == PCI_COMMAND_MEMORY && !master);
    return m->ee;
}
static int mhi_pm_suspend(struct mhi_controller *m)
{
    assert(master && ready && m->state == MHI_STATE_M0);
    if (!suspend_result)
        m->state = MHI_STATE_M3;
    return suspend_result;
}
static int mhi_pm_resume(struct mhi_controller *m)
{
    assert(master && m->state == MHI_STATE_M3);
    waking++;
    if (!resume_result)
        m->state = MHI_STATE_M0;
    return resume_result;
}
static void mhi_power_down(struct mhi_controller *m, bool normal)
{
    assert(!pci.dev.data && aborted && !down++);
    graceful = normal;
    if (normal)
        assert(master && present);
    else
        assert(!master || !present);
}
static void mhi_unprepare_after_power_down(struct mhi_controller *m)
{
    assert(!master && down == 1 && !released++);
}
static void mhi_unregister_controller(struct mhi_controller *m)
{
    assert(released == 1 && !unregisters++);
}

#include "controller.inc"

static void setup(void)
{
    link = (struct mhi_controller){MHI_EE_AMSS, MHI_STATE_M0, "public fixture"};
    pci = (struct pci_dev){{&link}, PCI_D0};
    ready = present = master = true;
    command = PCI_COMMAND_MEMORY;
    graceful = false;
    saved = waking = aborted = down = released = unregisters = enabled_dma = 0;
    suspend_result = resume_result = save_result = 0;
    stage = BHI;
    assert(x55_pm.suspend(&pci.dev) == -EBUSY);
    assert(x55_pm.freeze(&pci.dev) == -EBUSY && x55_pm.poweroff(&pci.dev) == -EBUSY);
    trial_status(&link, MHI_CB_EE_MISSION_MODE);
    assert(stage == AMSS);
}
static void failed(void)
{
    assert(stage == FAILED && !link.fw_image && aborted == 1);
    assert(!master && x55_pm.suspend(&pci.dev) == -EBUSY);
    trial_shutdown(&pci);
    trial_remove(&pci);
    assert(!pci.dev.data && down == 1 && released == 1 && unregisters == 1 && !graceful);
    assert(x55_pm.suspend(&pci.dev) == -ENODEV && x55_pm.resume(&pci.dev) == -ENODEV);
}

int main(void)
{
    setup();
    suspend_result = -EBUSY;
    assert(x55_pm.suspend(&pci.dev) == -EBUSY && master && !aborted && !saved);
    suspend_result = -EAGAIN;
    assert(x55_pm.suspend(&pci.dev) == -EBUSY && master && !aborted && !saved);
    suspend_result = 0;
    for (int i = 1; i <= 1024; ++i) {
        assert(!x55_pm.suspend(&pci.dev) && !master && saved == i);
        assert(!x55_pm.resume(&pci.dev) && master && waking == i);
        assert(stage == AMSS && enabled_dma == i);
    }
    trial_remove(&pci);
    assert(graceful && down == 1 && !master && unregisters == 1);
    setup();
    save_result = -EIO;
    assert(x55_pm.suspend(&pci.dev) == -EIO);
    failed();
    setup();
    suspend_result = -EIO;
    assert(x55_pm.suspend(&pci.dev) == -EIO);
    failed();
    for (int fail = 0; fail < 7; ++fail) {
        setup();
        assert(!x55_pm.suspend(&pci.dev));
        switch (fail) {
        case 0: present = false; break;
        case 1: pci.current_state = PCI_D3hot; break;
        case 2: command = 0xffff; break;
        case 3: command = 0; break;
        case 4: link.state = MHI_STATE_RESET; break;
        case 5: link.ee = 0; break;
        case 6: resume_result = -EIO; break;
        }
        assert(x55_pm.resume(&pci.dev) == -EIO);
        assert(waking == (fail == 6) && enabled_dma == waking);
        failed();
    }
    puts("PASS 1024 M3 cycles, busy, lost link, reset, shutdown and hibernation");
    return 0;
}
