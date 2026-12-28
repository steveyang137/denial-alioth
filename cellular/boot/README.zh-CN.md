# K40 外置 X55M 临时启动镜像

2026-12-28 已在本机用此镜像和单独加载的两份模块完成一次[无 SIM 启动并验证日用系统恢复](../../docs/X55_START.zh-CN.md)。镜像仅供内存启动，不能替代日用 `boot_b`。

这份镜像为手动加载专用驱动准备了 PCIe2 端点和内存固件目录。**镜像本身不会加载 X55M 固件。** 沿用[已在 K40 上识别到端点的 7.2.0 内核](../../docs/X55_PCIE.zh-CN.md)和日用 120 Hz initramfs，没有加入基带文件、蜂窝模块、设备专属数据或自动联网服务。磁盘上的日用系统、原枚举镜像和内核构建树保持原样。

[构建程序](package.py)核对两套原始构建的九项输出、原枚举镜像和日用启动包。使用各自的源码和设备树编译器在临时目录复现原枚举 DTB，追加[试验片段](trial.dtsi)后重新编译并逐字节比较。两次编译均沿用 32 条原有诊断，没有增加诊断。相对 guard4 的板级设备树，新树只多出 PCIe2 根端口的 `aspm-no-l0s` 和 `/chosen/denial,x55-boot`。面板、触控、Wi-Fi、蓝牙及其他节点保持不变。

| 本次预期读数 | 用途 |
| --- | --- |
| `/sys/firmware/devicetree/base/chosen/denial,x55-boot` 为 `v1` 加一个 NUL | 区分日用、枚举和本次临时镜像。标记仅用于辨认构建。 |
| `/soc@0/pcie@1c10000/pcie@0/wwan@0` 没有 `status`，有空的 `qcom,flashless` | 允许手工加载的专用驱动正常匹配，保留端口和板型校验。 |
| `module_blacklist=mhi_pci_generic` 与 `modprobe.blacklist=mhi_pci_generic` | 阻止通用驱动提前绑定。Wi-Fi 仍可使用 MHI 和 QRTR。 |
| 两个 `systemd.mask` 分别覆盖 `ModemManager.service` 和 `dbus-org.freedesktop.ModemManager1.service` | 此次启动中同时限制主服务和 D-Bus 别名。 |
| `firmware_class.path=/run/alioth-x55` | 只设置内核初始搜索路径。日用 initramfs 的 `firmwaresearchpath` 钩子随后会将其覆盖为 `/usr/lib/firmware/kupfer`。真机须先核对 `/sys/module/firmware_class/parameters/path` 的实际值，仅在试验期间临时切换到内存目录并读回确认，结束后恢复原值。虚拟机使用单独的测试 initramfs，未运行此钩子。 |

内核会在 PID 1 的挂载命名空间查找固件。目录内应保留驱动请求的相对路径。自定义目录缺项时，7.2 仍会查找 `/lib/firmware/updates/7.2.0`、`/lib/firmware/updates`、`/lib/firmware/7.2.0` 和 `/lib/firmware`，并支持压缩文件。真机加载前仍需验证本机文件来源、完整性和临时目录权限，排除同名回退文件，核对临时镜像参数、实际服务和驱动绑定。测试镜像不授权任何真机操作。

## 离线复核

从仓库根目录运行。需要已有的 [PCIe2 双构建缓存](../../docs/X55_PCIE.zh-CN.md)、日用系统底包、交叉工具链、用户和网络命名空间以及 ARM64 QEMU。第一次生成到空目录时对第一条命令省略 `--check`，已有目录将比较全部文件。第二条命令运行八项检查，设置 `ALIOTH_X55_E2E=1` 可将完整构建和来宾回放加入同一组测试。

```sh
unshare --user --map-current-user --net -- python3 -IB cellular/boot/package.py --check
python3 -IB tests/test_alioth_cellular_boot.py -v
```

[离线验证](checks.py)用底包 ARM64 版 kmod 和 systemd 生成器分别回放日用参数与临时镜像参数。前者的根文件系统会为实测 PCI 组合选择通用驱动，后者在 initramfs 和根文件系统都不自动加载 X55 驱动。两种情况下 Wi-Fi 的七项依赖相同。临时镜像生成两个指向 `/dev/null` 的服务屏蔽链接。

两次无盘、无网络、无设备透传的 ARM64 来宾测试在虚拟 PCIe2 端口上使用 xHCI 对照端点。它们均能绑定 xHCI，完成 22 个日用模块及 guard4 版 Sahara 的加载和卸载。临时参数使底包和 guard4 两个版本的 `mhi_pci_generic` 均返回 `EPERM`。[来宾测试](test-policy.h)用 inotify 核实 cfg80211 通过内核固件加载器打开两个文件。第一次加载时，内存目录尚未创建，内核从 `/lib/firmware` 打开公共无线规则库和签名。把同一对测试文件移入 `/run/alioth-x55` 后再次加载，内核从新目录打开两者。上述对照没有运行专用基带模块，无法验证真机的签名接受、BHI、Sahara 传输、AMSS 或射频状态。

输出目录为 `out/alioth-x55-boot-v1/`。其中 `output.sha256` 记录这份候选构建的逻辑输出，九项中仅设备树摘要与原枚举内核不同。新 DTB 追加在镜像内核之后，没有写回原来的两个内核目录。清单中的 `phone_tested` 仅表示封装时的状态。

| 产物 | SHA-256 |
| --- | --- |
| `alioth-7.2.0-x55-boot-v1.img`，30,081,024 字节 | `624006e0edab2485ca114294a348401a6da51155e8b489c76a4e24ea2f9655c5` |
| 内核 Image.gz | `88c69009cbbe43beac8af602fb4fef8b0cf52c5896683fa545058118d1034728` |
| 设备树 | `c7169e5462637097b9533e5053e3b8282192104fb53b0b9846721d4cf5535f2f` |
| 日用 initramfs | `f86193ad0e48c792b30349a9ce8c588193eff050362cf1ae37934e60b56728a0` |
