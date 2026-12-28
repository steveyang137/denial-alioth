// SPDX-License-Identifier: GPL-2.0-only
/* Replay the trial controller's callbacks against in-memory services only. */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

enum mhi_ee_type { MHI_EE_PBL, MHI_EE_SBL, MHI_EE_AMSS, MHI_EE_WFW };
enum mhi_state { MHI_STATE_RESET, MHI_STATE_SYS_ERR };
enum mhi_callback { MHI_CB_EE_MISSION_MODE, MHI_CB_EE_RDDM, MHI_CB_SYS_ERROR,
                    MHI_CB_FATAL_ERROR, MHI_CB_IDLE };
struct device { void *data; };
struct pci_dev { struct device dev; };
struct pci_device_id { int id; };
struct device_attribute { int unused; };
struct mhi_controller {
    struct device *cntrl_dev;
    uint64_t iova_stop;
    const char *fw_image, *name;
    enum mhi_ee_type ee;
    enum mhi_state dev_state;
    unsigned int pm_state, mru;
    int read_reg, write_reg, runtime_get, runtime_put;
    void (*status_cb)(struct mhi_controller *, enum mhi_callback);
};
struct mhi_pci_dev_info {
    unsigned int dma_data_width, mru_default, bar_num, config;
    const char *name, *fw;
};
typedef uint32_t u32;
typedef int atomic_t;
#define ATOMIC_INIT(x) (x)
#define atomic_set(p, v) (*(p) = (v))
#define WRITE_ONCE(x, v) ((x) = (v))
#define fallthrough __attribute__((fallthrough))
#define BIT(n) (1UL << (n))
#define DMA_BIT_MASK(n) ((UINT64_C(1) << (n)) - 1)
#define sysfs_emit(buf, ...) snprintf(buf, 64, __VA_ARGS__)
#define read_lock_irqsave(lock, flags) ((flags) = 1)
#define read_unlock_irqrestore(lock, flags) assert(flags)
#define pci_get_drvdata(pci) ((pci)->dev.data)
#define pci_set_drvdata(pci, val) ((pci)->dev.data = (val))
#define dev_get_drvdata(d) ((d)->data)
enum { mhi_pci_read_reg, mhi_pci_write_reg, mhi_pci_runtime_get, mhi_pci_runtime_put,
       PCI_D3hot, GFP_KERNEL };

static int atomic_cmpxchg(atomic_t *ptr, int old, int next)
{
    int prior = *ptr;
    if (prior == old)
        *ptr = next;
    return prior;
}

static struct pci_dev endpoint;
static struct mhi_controller mock;
static const struct mhi_pci_dev_info profile = {
    32, 32768, 0, 1, "qcom-sdx55m-alioth", "qcom/sdx55m/sbl1.mbn",
};
static bool board;
static char failure, calls[64];
static unsigned int n;

static const struct mhi_pci_dev_info *mhi_pci_get_dev_info(struct pci_dev *dev,
                                                            const struct pci_device_id *id)
{
    return dev == &endpoint && id && id->id == 1 ? &profile : NULL;
}
static bool trial_tree(void) { return board; }
static int call(char step)
{
    assert(n + 1 < sizeof(calls));
    calls[n++] = step;
    calls[n] = 0;
    return step == failure ? -EIO : 0;
}
static void *devm_kzalloc(struct device *dev, size_t len, int flags)
{
    assert(dev == &endpoint.dev && len == sizeof(mock));
    return call('A') ? NULL : &mock;
}
static int mhi_pci_claim(struct mhi_controller *mhi, int bar, uint64_t mask)
{
    assert(!bar && mask == UINT32_MAX && mhi->cntrl_dev == &endpoint.dev);
    return call('C');
}
static int mhi_pci_get_irqs(struct mhi_controller *mhi, int config) { return call('I'); }
static int mhi_register_controller(struct mhi_controller *mhi, int config) { return call('R'); }
static int mhi_prepare_for_power_up(struct mhi_controller *mhi) { return call('P'); }
static enum mhi_ee_type mhi_get_exec_env(struct mhi_controller *mhi) { return mhi->ee; }
static enum mhi_state mhi_get_mhi_state(struct mhi_controller *mhi) { return mhi->dev_state; }
static int mhi_async_power_up(struct mhi_controller *mhi)
{
    assert(mhi->ee == MHI_EE_PBL && mhi->fw_image == profile.fw);
    return call('B');
}
static void alioth_sahara_abort(void) { call('X'); }
static void mhi_power_down(struct mhi_controller *mhi, bool graceful)
{
    assert(graceful && calls[n - 1] == 'X');
    call('D');
}
static void pci_clear_master(struct pci_dev *dev) { call('c'); }
static void mhi_unprepare_after_power_down(struct mhi_controller *mhi) { call('p'); }
static void mhi_unregister_controller(struct mhi_controller *mhi) { call('r'); }
static void pci_set_power_state(struct pci_dev *dev, int state)
{
    assert(state == PCI_D3hot && !dev->dev.data);
    call('H');
}

#include "controller.inc"

static const struct pci_device_id matched = {1}, neighbor = {2};
static void reset_case(char fail)
{
    assert(!endpoint.dev.data);
    stage = IDLE;
    mock = (struct mhi_controller){0};
    n = 0;
    calls[n] = 0;
    failure = fail;
    board = true;
}

static void rejected(const char *expected, int err)
{
    assert(trial_probe(&endpoint, &matched) == err);
    assert(!endpoint.dev.data && !strcmp(calls, expected));
    assert(trial_probe(&endpoint, &matched) == -ENODEV && !strcmp(calls, expected));
}

static void cached(const char *expected)
{
    char value[64];
    assert(x55_state_show(&endpoint.dev, NULL, value) > 0);
    assert(!strcmp(value, expected));
}

int main(void)
{
    const char *expected[] = { "A", "AC", "ACIc", "ACIRc", "ACIRPrc", "ACIRPBprc" };
    for (unsigned i = 0; i < sizeof(expected) / sizeof(*expected); i++) {
        reset_case("ACIRPB"[i]);
        rejected(expected[i], i ? -EIO : -ENOMEM);
    }
    reset_case(0);
    mock.ee = MHI_EE_AMSS;
    rejected("ACIRPprc", -EIO);
    reset_case(0);
    mock.dev_state = MHI_STATE_SYS_ERR;
    rejected("ACIRPprc", -EIO);

    reset_case(0);
    board = false;
    assert(trial_probe(&endpoint, &matched) == -ENODEV);
    board = true;
    assert(trial_probe(&endpoint, &neighbor) == -ENODEV);
    assert(!n && stage == IDLE);
    assert(!trial_probe(&endpoint, &matched) && stage == BHI);
    cached("pbl\n");
    mock.ee = MHI_EE_SBL;
    cached("sbl\n");
    mock.status_cb(&mock, MHI_CB_IDLE);
    assert(stage == BHI);
    mock.ee = MHI_EE_AMSS;
    mock.status_cb(&mock, MHI_CB_EE_MISSION_MODE);
    cached("amss\n");
    assert(stage == AMSS && trial_probe(&endpoint, &matched) == -ENODEV);
    trial_shutdown(&endpoint);
    trial_remove(&endpoint);
    assert(!strcmp(calls, "ACIRPBXDcprH"));
    assert(x55_state_show(&endpoint.dev, NULL, NULL) == -ENODEV);

    for (int reason = MHI_CB_EE_MISSION_MODE; reason <= MHI_CB_FATAL_ERROR; ++reason) {
        reset_case(0);
        assert(!trial_probe(&endpoint, &matched));
        mock.pm_state = MHI_PM_FW_DL_ERR;
        cached("firmware_error\n");
        mock.pm_state <<= 1;
        cached("controller_error\n");
        mock.ee = MHI_EE_WFW;
        mock.status_cb(&mock, reason);
        assert(stage == FAILED && !mock.fw_image && !strcmp(calls, "ACIRPBX"));
        mock.ee = MHI_EE_AMSS;
        mock.status_cb(&mock, MHI_CB_EE_MISSION_MODE);
        assert(stage == FAILED && !mock.fw_image);
        trial_remove(&endpoint);
        assert(!endpoint.dev.data && trial_probe(&endpoint, &matched) == -ENODEV);
        assert(!strcmp(calls, "ACIRPBXXXDcpr"));
    }
    puts("PASS setup failures, single attempt, cached state, abort and shutdown order");
    return 0;
}
