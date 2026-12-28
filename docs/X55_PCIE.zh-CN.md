# Redmi K40 首次识别外置 X55M

> 后续在 2026-12-28 用独立镜像完成了[固件加载和 AMSS 启动](X55_START.zh-CN.md)，并在[无卡控制试验](X55_RADIO.zh-CN.md)中读到两个物理空槽。下文记录前一天的枚举测试，原镜像仍禁止绑定驱动。

**2026-12-27，国行 Redmi K40 在一次临时启动中识别到了 X55M。** 两次读数都在 `0002:01:00.0` 看到主设备号 `17cb:0306`、子系统号 `17cb:010c`。端点未绑定驱动。测试后已重启回 B 槽日用 power4，PCIe2 恢复关闭。

本次只验证了 PCIe 枚举。没有上传基带固件、写入分区、使用 SIM 卡或请求网络注册。MHI 启动、移动数据、通话、短信和真实 GNSS 仍待验证。两次读数间隔两秒，来自同一次启动，尚无冷启动成功率、长期功耗或挂起恢复数据。

## 真机记录

机主明确允许通过 USB 从内存临时启动一次，已取出 SIM 卡。启动前核对了机型、B 槽、运行内核、供电、温度和日用系统的恢复条件。`boot_b` 前 30,085,120 字节与日用 120 Hz 镜像摘要一致。下表时间均为 UTC，保留了[脱敏读数](../tests/fixtures/k40-x55-probe.json)。

| 时间 | 观察 |
| --- | --- |
| 18:24:55 | 通过 Fastboot 临时启动 30,081,024 字节的枚举镜像。 |
| 18:25:29 | 确认正在运行试验内核。PCIe2 根端口和 X55M 端点均存在，PCI 主号、子系统号和两个设备树节点均匹配。USB 正常受电，电量 88%，电池温度 30.0 °C。 |
| 18:25:31 | 再次读到相同的端点与绑定状态。两次均确认内核加载限制生效，`mhi_pci_generic` 与 `alioth_sahara` 均未加载，端点没有驱动。随后请求正常重启。 |
| 18:26:31 | 以普通用户经 USB 核对 B 槽已恢复原 power4，控制器设备树状态为 `disabled`。USB 正常受电，电量 88%，电池温度 31.0 °C。 |

这次读到的子系统号有助于选择驱动。power4 原版 `drivers/bus/mhi/host/pci_generic.c` 的 PCI 表会把这一组合选为 `mhi_foxconn_sdx55_info`。后续应核对这块板的无闪存配置和实际通道，单凭主号相同无法确定启动方式。关于本机固件目录项和仍待确认的文件来源，见[原厂文件记录](STOCK_MODEM.zh-CN.md)与蜂窝验收条件。

## 如何只观察枚举

[构建脚本](../cellular/pcie/build.sh)沿用 Linux 7.2.0 power4 配置，只取 [guard4 的板级设备树部分](../kernel/optional/alioth-cellular.patch)。保留原有驱动选择及面板 v1 的 initramfs。试验没有加入默认的 `kernel/series`。相对 guard4 的编译设备树，逐项对照全部节点及属性只有以下三处差异。

| 节点 | 差异 | 作用 |
| --- | --- | --- |
| `/soc@0/pcie@1c10000/pcie@0` | 增加 `aspm-no-l0s` | 在 PCIe2 标记禁用链路 L0s，沿用原厂 DT 的 `qcom,no-l0s-supported` 和 Perpetua 的根端口约定。 |
| 该端口下的 `wwan@0` | 去掉 `qcom,flashless` | 缺少 guard4 专用配置要求的许可属性。 |
| 同一端点 | 增加 `status = "disabled"` | 保持控制器和 PHY 启用，同时阻止端点绑定驱动。 |

这里依赖锁定的 7.2 源码行为。`drivers/pci/of.c` 中的 `pci_set_of_node()` 仍会关联已禁用的子节点。`drivers/pci/bus.c` 中的 `pci_bus_add_device()` 见到该子节点后跳过 `pci_dev_allow_binding()`，驱动匹配由此停止。另在启动参数中同时用 `module_blacklist` 和 `modprobe.blacklist` 排除 `mhi_pci_generic,alioth_sahara`。没有禁用 WLAN 共用的 MHI 核心。

原版 7.2 的 ASPM 代码默认在设备树平台启用双方支持的 L0s 和 L1。[链路补丁](../cellular/pcie/link.patch)在有标记的上游端口排除 L0s 能力，并在恢复两端控制值前清掉 L0s 位。L1 设置不变。Wi-Fi 所在的 PCIe0 未标记，蓝牙走 UART。此次没有读取真机链路寄存器或测量实际省电状态。

[状态读取器](../scripts/read-alioth-x55-link.py)只读缓存的设备树、PCI 标识、驱动链接和内核模块状态。只有主号和子系统号、端点归属、未绑定状态及模块策略全部匹配，才报告 `x55_visible_unbound`。无权读取内核加载限制时结果可能为 `incomplete`。在当前日用系统上预期为 `pcie2_disabled`。各属性依次读取，快照不具备原子性。

## 离线复核

在已有两份构建缓存的 Linux 主机，从仓库根目录运行。下列命令不连接手机。最后一项需要用户与网络命名空间、ARM64 构建根、bwrap 和 QEMU。

```sh
python3 -IB scripts/verify-alioth-candidates.py x55-probe
python3 -IB tests/test_alioth_cellular_pcie.py -v
unshare --user --map-current-user --net -- python3 -IB cellular/pcie/package.py --check
```

- [11 项专项测试](../tests/test_alioth_cellular_pcie.py)核对独立构建的 9 项输出、启动包回读、设备树资源与 Wi-Fi 和蓝牙节点。另验证损坏的镜像、读数缺失、模块策略异常、设备身份不符和端点在读取期间消失。两份设备树在合成 sysfs 上分别回放临时系统和恢复后的读数。
- [C 回放](../cellular/pcie/test-aspm.c)从 7.2 源码提取 `pcie_aspm_override_default_link_state()` 和 `pcie_aspm_cap_init()`，原版与补丁版各测 512 种端口标记、两端能力及初始控制位的组合。验证 L0s 不被写回、保留 L1 和其他控制位，以及未标记端口行为不变。寄存器读写为内存模拟，未模拟真实时钟、链路延迟和 L1 子状态时序。
- [三组 ARM64 虚拟机对照](../cellular/pcie/vm.py)使用虚拟 xHCI 端点和该镜像的内核。允许绑定时 xHCI 驱动正常接管，禁用端点后仍能枚举且无驱动绑定。再加模块加载限制后，原版和 guard4 的 MHI PCI 模块以及 Sahara 模块均被拒绝。三组均通过 22 个日用模块的装卸检查。虚拟机没有连接真实基带。

若要从头构建，需要内核构建环境、对应 power4 与面板 v1、guard4 缓存及原有虚拟机输入。只在没有 `build/alioth-kernel-x55-v1-{a,b}` 的新构建目录执行第一组命令。已有完整构建使用上面的复核命令。

```sh
for label in x55-v1-a x55-v1-b; do
    bash scripts/in-build-root.sh unshare --net -- env JOBS=6 bash cellular/pcie/build.sh "$label" || exit 1
done
unshare --user --map-current-user --net -- python3 -IB cellular/pcie/package.py
```

[封装程序](../cellular/pcie/package.py)生成 `out/alioth-x55-probe-v1/`。其中 `manifest.json` 的 `phone_tested` 为构建时封存的 `false`，后续实机记录单独存放，原产物与[固定清单](../metadata/alioth-candidates.sha256)保持一致。

| 产物 | SHA-256 |
| --- | --- |
| 试验前的日用镜像 | `2a4562e5d2f757392973bdedcfde4bdc640340eac61555d2d88edd0c613812c6` |
| `alioth-7.2.0-x55-probe-v1.img` | `09f776f1636792b3cc5e672919882865bb2372e3160425c2e3c39a5a73360e77` |
| 试验内核 `Image.gz` | `88c69009cbbe43beac8af602fb4fef8b0cf52c5896683fa545058118d1034728` |
| 试验 DTB | `3995e40ba9ef2b3cfdb3edd69d54e84e3d8d06fb653ef2ce05b12da728a25fab` |
| 继续沿用的 120 Hz initramfs | `f86193ad0e48c792b30349a9ce8c588193eff050362cf1ae37934e60b56728a0` |
