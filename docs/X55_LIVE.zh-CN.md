# K40 正常开机后的无卡 LTE 信号格

截至 2026-12-29，已在普通启动的 K40 上通过内存设备树启用 PCIe2，并识别 X55M。第一次限时测试停在驱动归属检查，已恢复原日用状态。常驻服务尚未安装。[第十轮实测](X55_RADIO.zh-CN.md#第十轮信号格)的两次 −90 dBm 来自临时内核。

## 日用内核真机记录

| 测试 | 观测 | 恢复 |
| --- | --- | --- |
| [首次限时运行](../tests/fixtures/k40-x55-live.json) | power4 运行中识别 `17cb:0306 / 17cb:010c`，链路 8.0 GT/s ×2，IOMMU 为 DMA 模式。端点未绑定，已指定 `alioth-x55-pci`。服务发现通用驱动已载入，在准备固件前退出，读数 0 条 | 清理后通用驱动引用数、绑定数和端点向量数均为零。正常重启回到 B 槽，PCIe2 关闭，试验文件消失，原组合桌面仍为默认 |

第一次的检查把已载入的通用驱动一律视作冲突。修订后，启动前仍要求通用驱动缺席。专用驱动名在端点添加事件之前生效。若系统随后自动载入通用模块，须确认其已完成注册、引用数为零、没有依赖方或绑定设备，模块和驱动的双向链接一致。运行中持续检查专用驱动归属。不会卸载通用驱动或共享的 MHI 核心。

## 开机流程

1. 保留现有 B 槽、日用 Linux 7.2.0 power4、设备树、initramfs 和内核命令行。Linux 的[用户空间服务](../cellular/live/alioth-x55-live.service)等待移动桌面设置就绪，不阻塞图形登录。原桌面、九宫格和 PIN 继续使用各自的现有实现。
2. [运行前检查](../cellular/live/runtime.py)确认板型、内核构建标记、活动槽、启动镜像已知范围、initramfs 和软件摘要。手机的原厂文件仅从本机只读获取，不修改引导或基带分区。进入硬件步骤之前先把本次启动标记同步到普通 Linux 文件系统。
3. [板级模块](../cellular/live/board/board.c)通过 Linux OF changeset 在本次启动的内存设备树中补齐供电引用、侧带引脚、端点和 MSI 映射。先等 PHY 绑定，再启用 PCIe2。仅接受 `0002:01:00.0` 的 `17cb:0306 / 17cb:010c`。端点最初禁用，专用驱动匹配和 L0s 检查完成后才开放。保留 Wi-Fi 的 PCIe0 配置。通用 MHI 驱动只在枚举窗口临时加入运行时模块加载黑名单。
4. 日用内核未在早期初始化 GIC MBI。[同平台 SDX55M RFC](https://kernelthread.org/t/20261211-work-sdx55m-rfc-b4-v1-0-760486466777@dawidwrobel.com)报告过 DesignWare 内置 MSI 接收器在此类设备上的问题。这里沿用[已实测的引脚和中断分配](X55_PCIE.zh-CN.md)，用独立的 [PCI MSI 父域](../cellular/live/board/mbi.h)管理 INTID 864 至 895。要求严格 DMA 地址转换，核对每个中断的父域和目标映射。四个向量未全部通过检查时不提交固件。共用一个映射的多消息 MSI 在最后一个向量释放后才解除映射。
5. 只在手机上挂载受限、禁止换出的 tmpfs，校验并封存原厂文件和本机 EFS、DDR 只读副本。完成 SBL、AMSS 确认后恢复原固件搜索路径。仅允许[两个临时对象](../cellular/radio/RAM_SERVICE.zh-CN.md)在锁定内存中读写，各限 128 KiB。正常退出时清零并检查，原分区没有写回路径。
6. [控制程序](../cellular/live/monitor.py)复用前一轮的空槽和模式复核。需要连续两次物理双空、逻辑为空或无应用的 `no_atr`、模式一致、未注册且未报告限制。初始模式 5 时仅请求一次临时低功耗，复核后按需请求一次在线。等 62 秒，再取两组相隔 5 秒的在线证据。无主动搜网、注册、拨号或数据连接命令。
7. [持续监测](../cellular/live/ipcr/live-ipcr.patch)每轮先查逻辑卡、物理槽、工作模式、注册和制式，再取 LTE 功率。两次采样之间等待约 5 秒。进入循环后禁止再设置工作模式。失去空槽证据、出现注册或限制、控制通道异常时退出。一次没有 LTE RSRP 就撤回读数。

## 手机能看到什么

[日用显示模块](../desktop-live-v0712/x55_live.dart)只读 `/run/alioth-x55-live/reading`。这是由 root 原子替换的单行 ASCII 文件，使用本次启动内递增的序号和包含休眠时间的毫秒时间戳。时间精度为 10 毫秒。例如下行是合成数据。

```text
X55v2 9 143820 no-sim searching lte -90
```

状态栏、锁屏和下拉面板共享同一读数。−115、−105、−95、−85 dBm 依次对应一到四格的下限。叉号表示无卡且未注册。读数缺失、撤回、倒序或满 12 秒时，清除测量值。只接受 −140 至 −44 dBm。休眠恢复后重新判断新鲜度，不唤屏，不写绘制回执，不对外暴露网络名称、位置或身份。

[开关检查](../cellular/live/policy.py)读取 Denial 飞行偏好、NetworkManager 的网络和 WWAN 开关、WWAN rfkill、系统关机状态、供电和电池温度。飞行模式下不启动。运行中禁止无线电时撤回显示、关闭控制链并卸载本次启动的专用 MHI 驱动。没有实测天线端的射频关断，不能以图标或驱动卸载作为射频静默证明。没有插卡识别、网络注册和通话验证。

## 停止和回退

- 设备启动时只尝试一次。正常关停后删除 `/var/lib/alioth-x55-live/pending`。异常断电、硬件错误或清理不完整会保留此标记，下次启动跳过服务。单次试跑只使用 `/run`，不安装开机入口。
- 日用服务不会因失败自动重启或重启手机。Qualcomm 根控制器没有完整的热移除回调。板级模块、根端口和运行时设备树改动保留到本次关机，普通重启会重新读取原设备树。停用开机服务后再重启即可保持 PCIe2 关闭。再次关闭飞行模式不会在同一次启动中重复加载固件。
- [系统睡眠处理](../cellular/live/board/pm.h)让 MHI 进入 M3，关闭总线主控，保留 PCI 设备的 D0 配置。恢复时确认链路、AMSS 和 M3 后才允许 DMA。发生故障后由服务撤下读数并卸载专用驱动，不重传固件。保留链路可能增加待机耗电。
- 系统准备写盘休眠时先停止服务。若控制器仍绑定，驱动拒绝写盘休眠。真实睡眠恢复、长时间温度、待机耗电及正常启动稳定性仍需独立验证。

## 离线复核

| 范围 | 结果 |
| --- | --- |
| [日用驱动构建](../cellular/live/build.py) | 两份 power4 构建的四个模块逐字节相同。每份启动四次无盘、无网络的 ARM64 虚拟机，覆盖 MSI、MSI-X、供电参数错误和设备不匹配 |
| [虚拟 PCI](../cellular/live/board/guest.c) | 同 ID、异名的驱动在专用驱动绑定前和卸载后均未接管。四路 GIC 中断各触发一次并全部释放。QEMU 未提供 MBI 门铃，使用虚拟 GIC pending 位触发。未验证物理端点的 MSI 写入或高通 PHY |
| [休眠回放](../cellular/live/board/test-pm.c) | 使用实际回调和模拟硬件完成 1,024 次 M3 循环，另检查忙碌、失链、复位、状态保存失败、恢复失败和写盘休眠 |
| [控制回放](../tests/test_alioth_cellular_live_ipcr.py) | 主机和 ARM64 各完成 65,574 次合成事务，覆盖 65535 回到 1、流控、顺序及失败停止 |
| [服务回放](../tests/test_alioth_cellular_live_runtime.py) | 主机与 ARM64 Python 均验证三分钟 36 条合成信号、异常退出、开机保护、温度、飞行和旧读数撤回 |
| [界面回放](../desktop-live-v0712/test) | 34 项 Flutter 测试，包括正常启动、显示过期、休眠恢复、优先级与锁屏像素检查 |

公开源码可运行 `python3 -IB scripts/test-alioth-x55-source.py`。下列额外检查依赖完整工作区内已有的工具链、两棵内核构建树、ARM64 根文件系统和候选产物。

```sh
unshare --user --map-current-user --net -- python3 -IB cellular/live/build.py --check
unshare --user --map-current-user --net -- python3 -IB cellular/live/replay.py
python3 -IB cellular/live/release.py --check
python3 -IB scripts/verify-alioth-candidates.py x55-live x55-service
```

## 独立复核界面

使用[前一版界面复核](X55_STATUS.zh-CN.md#独立复核界面)列出的原版 Denial 0.7.12 源码、工具链和离线 Flutter 缓存。以下命令在新目录中应用两层显示改动，保留原来的锁屏和状态栏用例，并检查日用数据源的切换、过期和撤回。

```sh
python3 -IB desktop-live-v0712/test/fixture.py /path/to/denial build/live-marks
cd build/live-marks
flutter pub get --offline
flutter test --no-pub --concurrency=1
```
