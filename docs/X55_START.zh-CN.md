# K40 首次用本机固件启动 X55M

**2026-12-28，国行 Redmi K40 的外置 X55M 在 Linux 7.2.0 上进入 AMSS（Mission Mode）。** 从请求加载专用 PCI 驱动算起，约 2.54 秒时首次同时确认运行态和运行通道，随后连续观察约 2.05 秒。测试结束后重启回原 B 槽，日用 power4 仍关闭 PCIe2。日用系统目前不能通过这套驱动使用移动网络。

本次为机主同意的一次无 SIM、内存启动试验，使用手机自己的 `modem_b` 与外置基带专属数据。没有刷写分区、切换槽位、写回 EFS 或校准数据，也没有主动请求网络注册或拨号。未测量射频活动。此前的[枚举镜像](X55_PCIE.zh-CN.md)只证明端点可见。

> 后续[无卡试验](X55_RADIO.zh-CN.md)已确认独立 IPCR 通道和 UIM、DMS、NAS 应答。两个物理槽均报告空槽。第八轮经临时低功耗后两次读到在线，第九轮读到了 LTE 接收功率。两轮主动搜网均返回错误 70。以下仅记录首次启动。

## 本机证据

原始记录只保留[去标识化的阶段、文件编号、供电与时间](../tests/fixtures/k40-x55-start.json)。下表第一列是手机端以单调时钟采样的时间，从执行 PCI 模块加载命令前算起。文件打开记录来自临时目录的 `IN_OPEN`，执行环境来自 `0002:01:00.0` 下同一 MHI 控制器的内核事件。每个数字表示第一次在采样中看到该结果，实际硬件切换可能更早。

| 时间 | 实测结果 |
| --- | --- |
| 4 ms | `alioth-x55-pci` 已绑定，参数为 `Y`。MHI 仍在 PBL，内核已打开 ID 21 的 `sbl1.mbn`。 |
| 308 ms | 收到 `SECONDARY BOOTLOADER`，启动通道 `SAHARA` 已绑定，观察到 ID 34 请求。 |
| 927 ms | 已确认 10 个不同的 ID，已开始请求 ID 8。 |
| 2,210 ms | 12 个不同的 Sahara 请求编号均收到成功的 `END_IMAGE`，包括 ID 8 和 ID 6。 |
| 2,424 ms | 读取末尾已看到 `SAHARA_EFS` 的驱动链接，先前读取的状态仍是 SBL。驱动链接可能在探测完成前出现，各项也依次读取。此帧未通过完整判据。 |
| 2,537 ms | 已收到 `MISSION MODE`。控制器回调与 MHI 缓存均为 AMSS，原启动通道已移除，10/11 的 `SAHARA_EFS` 由专用客户端接管。 |
| 4,588 ms | 运行态与通道仍符合条件。启动和运行通道各成功探测一次，没有报告传输错误或未知 ID。结束试验。 |

只看到 PCI 设备、驱动绑定、打开文件或异步上电成功，均不能单独断言基带已经启动。[状态采集](../cellular/firmware/observe.py)还要求 ID 6 与 8 都已完成、已请求和成功结束的集合相同、对应文件和首段均有打开记录。此次还捕获了两个阶段事件。[回放测试](../tests/test_alioth_cellular_start.py)核对了两次完整确认、试验前后读数和发布文件摘要。

### 准备了 17 份，实际打开 13 份

| 来源 | 编号 | 本次结果 |
| --- | --- | --- |
| `modem_b/image/sdx55m` 首段 | 21 | 经 BHI 后进入 SBL，单独计数 |
| 同目录的后续镜像 | 6、8、23、25、29、33、40、41 | 8 个编号均有成功结束记录 |
| 本机外置基带专属分区 | 16、17、20、34 | 4 个编号均有成功结束记录 |
| 同目录的其他备选镜像 | 36、37、38、42 | 已准备，本次没有请求，包括[短名 ID 38](STOCK_MODEM.zh-CN.md) |

上表按不同的文件编号计数。`IN_OPEN` 只报告文件被打开，未识别打开者或读取量。Sahara 由设备按需请求偏移与长度，成功结束记录来自基带的 `END_IMAGE` 状态，未测量每个文件传输了多少字节。首段由 MHI 主机处理，不计入 12 个 Sahara 编号。实际打开的 13 份含 9 份原厂公共文件和 4 份本机文件。

### 原厂来源及内存边界

- [只读核对](../cellular/firmware/handset.py)限定 `xiaomi,alioth`、B 槽、运行内核标识、分区标签、实际块设备号和容量。13 份公共文件共 88,645,703 字节。当前槽的文件逐份与[锁定的参考件](STOCK_MODEM.zh-CN.md)相符。参考件只在电脑上用于比对。不能由相同文件推断整机 ROM 地区或版本。签名校验沿用原厂启动链，主机工具没有单独验证厂商签名。
- [SDX55M 的 Linux RFC](https://kernelthread.org/t/20261211-work-sdx55m-rfc-b4-v1-0-760486466777@dawidwrobel.com)提供了同平台设备的文件来源，[镜像表](https://lists.openwall.net/netdev/2026/12/11/57)给出 ID。本机另行核对了 `mdm1m9kefs1`、`mdm1m9kefs2`、`mdm1m9kefs3` 各 8 MiB 及 `mdmddr` 1 MiB。专属分区按只读方式打开，使用 `sendfile` 在手机上复制到内存，只核对复制长度、文件属性和来源，不解析身份信息，不向电脑发送副本或专属摘要。
- [暂存目录](../cellular/firmware/ram.py)使用 PID 1 可见的独立 tmpfs，限制为 160 MiB，挂载时启用 `noswap,nodev,nosuid,noexec`，目录权限 `0700`，文件 `0400`。核对 [FAT16、文件摘要及读回](../cellular/firmware/oem.py)后将整个挂载点改为只读。未挂载原厂卷，未往系统固件目录安装文件。
- 日用 initramfs 的 `firmwaresearchpath` 钩子会将 `firmware_class.path` 改成 `/usr/lib/firmware/kupfer`。加载前排除默认路径同名目录，临时切换到 `/run/alioth-x55` 并读回。结束时恢复原值，卸载临时目录。此流程没有验证物理内存擦除，也不支持基带状态的长期保存。

## 本次退出和恢复

测试期间只通过 Fastboot 从内存启动独立镜像。镜像中没有专用驱动或固件。临时系统仍须显式加载经过校验的两个模块。[手机端函数](../cellular/firmware/trial.py)在一轮启动中仅准许一次尝试，先准备 Sahara，最后才允许控制器上电。控制器、客户端和手机端分别在错误或重复探测时停止。已提交到 MHI 的传输可能仍在完成。没有热卸载 Wi-Fi 共用的 MHI 核心。

本次正常重启后已通过固定主机身份的 USB SSH 复核。没有单独测量关机时的芯片电源状态。时间均为 UTC。

| 时间 | 结果 |
| --- | --- |
| 07:06:02 | 校验日用内核、120 Hz initramfs、`boot_b` 的日用镜像范围、供电和本机原厂文件。 |
| 07:06:11 | 核对 Fastboot 机型和 B 槽后发起一次内存启动。USB 网络就绪后传入两份专用模块。 |
| 07:07:13 至 07:07:17 | 实际加载、观察 AMSS、恢复固件搜索路径、卸载 tmpfs，随后请求正常重启。 |
| 07:08:33 | 重新登录，确认 power4、B 槽、PCIe2 关闭，专用模块与临时目录均不存在，USB 正常受电。试验前后电量均为 93%，电池温度均为 31 °C。 |

试验前后 `boot_b` 的前 30,085,120 字节均与日用镜像匹配，SHA-256 为 `2a4562e5d2f757392973bdedcfde4bdc640340eac61555d2d88edd0c613812c6`。校验范围不含分区尾部。试验用的 `boot` 包只用于内存启动，无需将它刷回任何分区。机主对本次临时启动的授权已使用。

## 复核与构建

以下命令均从仓库根目录执行，不连接手机。只复核[脱敏记录](../tests/fixtures/k40-x55-start.json)时，无需构建目录、厂商固件或手机专属文件。两项检查分别核对启动与清理顺序，以及从哪一帧开始满足完整的 AMSS 判据。它们能验证记录内部是否一致，不能测量手机现在的状态。

```sh
python3 -IB tests/test_alioth_cellular_start.py -v \
    Startup.test_trace_has_one_transfer_and_release \
    Startup.test_first_independent_amss_confirmation
```

进一步复核产物、公共固件文件与双构建，需要两套 [x55-v1 内核缓存](X55_PCIE.zh-CN.md)、[测试镜像](../cellular/boot/README.zh-CN.md)、[原厂参考件](STOCK_MODEM.zh-CN.md)、目标根和工具链。

```sh
python3 -IB scripts/verify-alioth-candidates.py x55-probe x55-stack x55-boot x55-start
python3 -IB cellular/firmware/reference.py
python3 -IB tests/test_alioth_cellular_start.py -v
unshare --user --map-current-user --net -- python3 -IB cellular/boot/package.py --check
unshare --user --map-current-user --net -- python3 -IB cellular/start/build.py --check
unshare --user --map-current-user --net -- python3 -IB cellular/firmware/guest.py --startup
```

两份产物首次生成时，先构建镜像再构建模块，分别去掉 `--check`。构建程序遇到已有但不匹配的输出会停止。手机端源代码通过 [bundle.py](../cellular/firmware/bundle.py) 的 `trial_library()` 组合为一份库，`run_once(modules)` 接受清单内的两个模块字节串。库本身没有 SSH、Fastboot、重启或自启动入口。本次由机主授权的外部会话负责供电检查、阻止休眠及无论成败都正常重启。下次重启、使用专属数据或可能产生射频活动的测试都需要重新确认。

| 可复核文件 | SHA-256 |
| --- | --- |
| `out/alioth-x55-boot-v1/alioth-7.2.0-x55-boot-v1.img` | `624006e0edab2485ca114294a348401a6da51155e8b489c76a4e24ea2f9655c5` |
| `out/alioth-x55-start-v1/alioth_x55_pci.ko` | `310e910b92b59e0ec97f98b050bc0df38060c7d46f757a63d1b05161a7b16a7c` |
| `out/alioth-x55-start-v1/alioth_sahara.ko` | `6875ad9130f5aca1ba2e0427ecf26f647e85364e5304e4da5822f198013ecef2` |

[双构建](../cellular/start/build.py)每份各使用日用和重编的 MHI 核心进行一次无盘 ARM64 来宾验证。默认许可为 `N`，即使显式许可，虚拟板也不能通过专用驱动的机型检查。[合成固件测试](../cellular/firmware/guest.py)另用真实 Linux 固件加载器验证 17 个文件名、路径覆盖与恢复、只读挂载、32/64 位请求及缺件退出。来宾没有真实基带、厂商固件或本机数据。

[控制器回放](../cellular/start/test-controller.c)提取相同的 PCI 上电、状态和关机函数，在主机及 ARM64 用户态模拟分配失败、中断和 MHI 初始化失败、错误状态、重复探测及正常退出。检查发生错误后不再次请求启动，以及关机时先停止继续提交传输，再请求 MHI 下电和释放资源。[客户端回放](../cellular/start/test-sahara.c)覆盖重复绑定、断开和传输中止。这些测试检查调用顺序，不测量实机电源时序。可用下列命令复跑整个启动专项。

```sh
unshare --user --map-current-user --net -- env ALIOTH_X55_E2E=1 \
    python3 -IB -m unittest discover -s tests -p 'test_alioth_cellular_start*.py' -v
```

## 长时间搜网时的同步检查

[SDX55M 上游提案](https://kernelthread.org/series/20261210-work-sdx55m-rfc-b4-a318fc2cde1f)记录了另一款设备在 AMSS 运行一段时间后发起 EFS 同步。K40 目前的短时观测没有覆盖完整的 300 秒搜网等待。AMSS 绑定成功也不能证明已经发生过一次完整同步。

[同一客户端的合成回放](../cellular/start/test-sahara.c)在不重新绑定的情况下连续模拟三轮收发，交替覆盖两种报文宽度、两个 2 MiB 合成区间和尾部恰好 16 字节时的分段。每次完成都检查下一次接收是否就绪、数据缓冲区与临时区间表是否清零、是否释放本轮唤醒请求。主机与 ARM64 用户态回放均通过。测试仅使用生成的固定字节模式，不连接手机，不读写设备专属数据。

## 首次启动未验证的部分

本次[启动专用控制器](../cellular/start/controller.c)只保留 SBL 2/3 和 AMSS 10/11。没有暴露 IPCR、IP_HW0，临时屏蔽了 ModemManager。一次短测无法证明 EFS 后续同步、连续启动成功率、休眠唤醒或长期功耗。后续[控制试验](X55_RADIO.zh-CN.md)已验证独立 QRTR 的三项服务、物理空槽、无卡上线和 LTE 接收功率。实际 SIM、成功搜网、网络注册、移动数据、电话、短信和 GNSS 仍待验证。原来的 [x55-stack-v1](../cellular/x55/README.zh-CN.md) 与 guard4 仍是各自的离线候选，未用于本次真机加载。
