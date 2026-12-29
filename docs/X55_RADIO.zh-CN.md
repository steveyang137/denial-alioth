# Redmi K40 无卡试验记录

**2026-12-29，[第十轮无卡 LTE 信号已显示到 Denial](#第十轮信号格)。** 两次读数都是 RSRP −90 dBm、RSSI −68 dBm，手机界面两次绘制带叉的 3/4 格。未注册，未主动搜网。该轮结束时已回到原 B 槽。后续正常开机验收另见[日用信号格](X55_LIVE.zh-CN.md)。十轮合计 198 个 QMI 请求，181 份成功回复，17 份错误回复。

**2026-12-28，[第九轮首次读到无卡 LTE 信号](#第九轮读到无卡信号)。** K40 报告 RSSI −52 dBm、RSRP −78 dBm。未注册，主动搜网返回 `70 InvalidOperation`，没有网络列表。九轮共 171 个 QMI 请求，154 份成功回复，17 份错误回复。已恢复日用 B 槽，PCIe2 关闭。

## 独立的临时启动

同一台国行 K40，两个卡槽均由机主取空。每次均使用此前[进入 AMSS 的内存镜像](X55_START.zh-CN.md)，从执行 PCI 模块加载命令前开始计时。时间为手机单调时钟第一次采到该结果的时刻，包含调度与采样延迟。AMSS 列要求运行态、执行环境事件、传输完成记录以及运行和控制通道都符合预期。服务列要求唯一的目标节点同时有 UIM、DMS、NAS。两列均满足稳定时间后才会发查询。

| 内存启动时间（UTC）和脱敏记录 | 原厂文件服务公告字 | AMSS | 三项服务到齐 | 匹配的回复 | 文件请求 |
| --- | --- | ---: | ---: | ---: | --- |
| [07:51:30](../tests/fixtures/k40-x55-radio.json) | 未提供 | 2.548 秒 | 34.633 秒 | 16/16 | 没有文件服务 |
| [08:16:26](../tests/fixtures/k40-x55-radio-pr.json) | `0x301` | 2.463 秒 | 34.597 秒 | 21/21 | 读取 0 次，拒绝 0 次 |
| [08:28:54](../tests/fixtures/k40-x55-radio-iid3.json) | `0x003` | 2.520 秒 | 3.650 秒 | 21/21 | 读取 0 次，拒绝 15 次写请求 |
| [10:02:02](../tests/fixtures/k40-x55-radio-tray.json) | `0x003`，复核空托盘 | 2.510 秒 | 3.578 秒 | 19/19 | 读取 0 次，拒绝 15 次写请求 |
| [10:21:54](../tests/fixtures/k40-x55-radio-settle.json) | `0x003`，延时采样 | 2.496 秒 | 3.607 秒 | 19/19 | 读取 0 次，拒绝 17 次写请求 |
| [10:46:57](../tests/fixtures/k40-x55-radio-ram.json) | `0x003`，两个临时对象 | 2.508 秒 | 停止前未到齐 | 无请求 | 读 9 次，写 1 次 |
| [11:52:58](../tests/fixtures/k40-x55-radio-flow.json) | `0x003`，双控制端口流控 | 2.508 秒 | 4.043 秒 | 21/21 | 读 15 次，写 3 次 |
| [12:16:43](../tests/fixtures/k40-x55-radio-power.json) | `0x003`，临时低功耗后在线 | 2.491 秒 | 4.028 秒 | 27/27 | 读 15 次，写 3 次 |
| [12:45:38](../tests/fixtures/k40-x55-radio-dwell.json) | `0x003`，在线后多等一分钟 | 2.487 秒 | 4.024 秒 | 27/27 | 读 15 次，写 3 次 |
| [02:38:06](../tests/fixtures/k40-x55-radio-status.json) | `0x003`，读信号并核对界面 | 2.484 秒 | 3.987 秒 | 27/27 | 读 15 次，写 3 次 |

表中前九轮在 2026-12-28，第十轮在 2026-12-29。文件请求按用户态收到的操作统计，可能包含重发。

首次只查逻辑卡状态。从第二次起增加物理卡槽查询、离线原因解码和只读文件服务。第三次相对第二次只更改了文件服务公告中的 32 位实例字段，仍使用同样的 PCI 和 Sahara 模块。[手机端程序](../cellular/radio/bundle_iid3.py)只替换了控制模块的预期摘要。[构建脚本](../cellular/radio/build_iid3.py)先核对前版实际编译的四份控制模块源码，再改变 `pr-transport.h` 中的一行。52 字节公告只有偏移 40、41 的字节发生变化。[回放](../tests/test_alioth_cellular_radio_iid3.py)逐字段对照公告，覆盖收到请求、拒绝写入和流控。

第二、三轮的服务到齐时间相差 **30.947 秒**，AMSS 时间只相差 57 毫秒。这是各一次实测。没有测量冷启动成功率，也不能由此推断开启了射频或加载了运营商配置。

## 前三轮的卡槽、工作模式和信号

| 项目 | 读到的结果 | 结论边界 |
| --- | --- | --- |
| 物理槽 `UIM 0x0047` | 第二轮 5 组双空。第三轮 4.724 秒两槽均未知，6.777 秒起连续 4 组双空 | 10 组中 9 组明确报告双空。首次尚未报告有效状态的一组单列 |
| 逻辑卡 `UIM 0x002f` | 第一轮 5 组双错误。第二轮 5 组双 `no_atr`。第三轮首组未知、随后 4 组双 `no_atr` | 第一轮未保留具体错误原因。没有实际 SIM，无法验收插入、读卡、PIN 状态或应用就绪 |
| 工作模式 `DMS 0x002d` | 三轮各 5 次 `offline`。后两轮都没有报告离线原因和硬件限制字段 | 无法确定离线根因。缺少可选字段也无法据此排除限制 |
| 服务状态 `NAS 0x0024` | 共 6 次未注册，未报告无线制式 | 没有主动注册或选择运营商 |
| 信号 `NAS 0x004f` 和强度 `0x0020` | 前者 6 次都返回 QMI 错误 74，后者 6 次都没有可用测量值 | 无有效 dBm 读数。无法判断周围有多少网络、信号强弱或覆盖情况 |
| 主动操作 | 三轮 `scan_sent=false`，具有开启请求能力的两轮均为 `enable_sent=false` | 实际开启无线电请求 0 次，搜网请求 0 次。没有取得搜网结果 |

[libqmi 的物理卡枚举](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-uim.h#L470-L485)把未知、空槽和有卡分开。[逻辑卡错误](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-uim.h#L251-L258)中的 `no_atr` 表示没收到卡的复位应答。按 [ETSI TS 102 221 第 6.2 节](https://www.etsi.org/deliver/etsi_ts/102200_102299/102221/17.04.00_60/ts_102221v170400p.pdf#page=36)，这是通信阶段的观测，原因可能不止一种。读取物理空槽不应依赖这个错误值。错误 74 表示[请求的信息不可用](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-errors.h#L296-L311)。

[第二、三轮的试验程序](../cellular/radio/pr_probe.py)与[内核检查](../cellular/radio/pr-gates.h)都要求连续两组逻辑卡、物理槽和工作模式满足条件。状态未知、无 ATR 或限制标志都不能用于放行。`empty_confirmed` 在这里表示完整的联合判据，物理槽结论单独看 `phase=physical`。正常开启请求上限为一次。即使应答成功，也须重新采样并确认在线，才能尝试一次搜网。详见 [QMI 数据格式](../cellular/radio/QMI.zh-CN.md)和[补充判据](../cellular/radio/REASONS.zh-CN.md)。

## 第四轮首次请求在线

[内核补丁](../cellular/radio/empty-tray.patch)和[手机端程序](../cellular/radio/tray_probe.py)分别判断逻辑卡状态是否与空槽相容。两项都须有效、没有应用，每项只能是空卡或卡级 `error` 且原因为 `no_atr`。仍须在同一组查询中读到两个物理槽明确为空，并复核工作模式。两组连续成立、未注册、基带未报告故障或限制后，才允许请求一次正常开启无线电。初次请求的结果不替代后续模式读数。

| 从加载开始计时 | 观测 |
| --- | --- |
| 7.614 至 7.647 秒、9.680 至 9.706 秒 | 两组均为逻辑双 `no_atr`、物理双空、模式 `offline` |
| 9.718 秒 | NAS 未注册，没有报告制式 |
| 9.728 秒 | 事务 8，唯一一次 DMS `0x002e` 在线请求返回 [52，设备尚未就绪](https://www.freedesktop.org/software/libqmi/libqmi-glib/latest/error.ProtocolError.html) |
| 11.853 秒、17.119 秒 | 复核两次双空，模式仍为 `offline`。没有重试或发起搜网 |
| 17.207 至 18.534 秒 | 两次信号查询报 74，两次强度查询无有效值。仍未注册 |

[另一份 K40 移植记录](https://github.com/qianxiao1234/alioth-mainline/blob/c15090c264703e5777f3865605e6abfe1f2d498a/alioth/README.md#L49-L53)在已能读 SIM 时也遇到同一错误 `0x34`（十进制 52）。本机未插卡，无法确定是否存在共同原因。第 12.560 秒才观察到第 15 次写请求被拒的计数，晚于在线请求的回复。日志按间隔汇总，计数时间不能充当最后一条请求的精确时间，也无法判定配置加载是否结束。

## 第五轮延时对照

与第四轮使用相同镜像、三份模块和原厂文件集合。[延时对照](../cellular/radio/bundle_tray.py)只将首次采样最早时间移至第 45 秒，跨过前两轮 34.6 秒左右才发现控制服务的时间点。等待期间继续检查 USB、温度、基带和文件服务，之后重新取得空槽和模式证据。45 秒是用来检验是否请求过早的取样点，没有厂商就绪保证。

| 从加载开始计时 | 观测 |
| --- | --- |
| 45.106 至 45.262 秒、47.368 至 47.521 秒 | 两组均为逻辑双 `no_atr`、无应用、物理双空、模式 `offline` |
| 47.608 秒、47.690 秒 | NAS 未注册。唯一一次请求在线仍收到错误 52 |
| 49.943 秒、55.217 秒 | 复核两次仍为双空且离线，未发起搜网 |
| 55.303 至 56.629 秒 | 两次信号查询报 74，两次强度查询无有效读数，仍未注册 |

[对照测试](../tests/test_alioth_cellular_radio_record.py)逐项核对了两轮的 19 份事务结果及最终决定。忽略时间和电池状态后均相同。将请求推迟 37.962 秒未使基带就绪。文件服务在第 45.068 秒和第 55.156 秒观察到累计拒绝数升至 16 和 17。第 45 秒时不能认定基带已完成所有初始化。

## 第六轮首次收到读取请求

[这一版](../cellular/radio/RAM_SERVICE.zh-CN.md)沿用第五轮的内存镜像和无线电时序，允许两个指定对象在本机锁定的内存中写入和读回。原厂文件及专属副本仍为只读。同时区分新旧会话的交接，记录读写请求到达驱动、入队和递交用户态的数量。两项变化在同一轮生效，不能单独归因。

| 观察点 | 结果 |
| --- | --- |
| 启动 | 第 2.508 秒进入 AMSS。停止时未取得持续 2 秒的稳定确认，未观察到三项控制服务同时就绪 |
| 写入 | 仅 1 个请求，命中 `server_check.txt` 并写完。没有看到它的读回请求或 `mcfg.tmp` 读写 |
| 读取 | 入站、入队、交付均为 9 次，失效和待交付均为 0。7 次进入只读原厂文件服务，另外 2 次被拒绝。没有记录请求路径 |
| 原厂服务 | 5 次收到末块确认，1 次只查大小，1 个会话仍活动。用户态生成 25 个 DATA 包、160,214 字节，包含可能尚未发出的分组。无法推出已交付的字节总数或不同文件的个数 |
| 结束 | 第 4.361 秒记录最终计数。一次发送分片持续重试至 850 毫秒上限，触发 `configuration_flow`。未发 QMI 请求，未取得新的卡槽或信号测量。两块对象缓冲区清零，固件路径已恢复，临时目录已移除 |

[发送循环](../cellular/radio/pr_probe.py)等待的原因可能是设备锁忙、MHI 队列忙或 QRTR 仍在等接收方确认。此轮将这些情况合并计时，不能据此断定缺失了哪条消息。[早期高通 IPC Router](https://github.com/aosp-mirror/kernel_msm/blob/78a2a6f47bffb3d6888a089e2a4ea62e14f6c135/net/ipc_router/ipc_router_core.c#L1911-L1923)会将继续发送通知的两个包头端口都设为控制端口，[本机原厂内核](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/2fdca387269615872d4ff798e8da7d33345c1338/net/qrtr/qrtr.c#L396-L424)按通知正文中的远端节点与端口查找流。第六轮驱动要求包头端口与传输直接对应。在合成回放中，双控制端口格式下第 11 个包未能入队，而直接格式可以继续。该对照不证明手机使用了哪种格式。

[流控对照实现](../cellular/radio/RAM_SERVICE.zh-CN.md#第六轮后的流控对照)保留原有的传输额度和等待时限。用合成输入能复现三种等待得到相同统计的情况，驱动增加了独立的计数以区分它们。

## 第七轮确认流控格式

[本轮记录](../tests/fixtures/k40-x55-radio-flow.json)与第六轮使用相同的内存镜像、PCI 和 Sahara 模块、原厂文件集合和采样时序。控制模块新增双控制端口识别和分项计数。文件服务仍只允许两个临时对象在锁定内存中写入，原厂文件只读。

| 观察点 | 结果 |
| --- | --- |
| 启动 | 第 2.508 秒进入 AMSS，第 4.043 秒三项服务到齐，第 4.532 秒通过稳定性复核 |
| 流控 | 第 4.019 秒已请求 6 次确认，均由双控制端口格式匹配。直接格式匹配 0 次。另有 4 次双控制端口通知不属于等待中的文件传输。QRTR 等待、MHI 队列忙、设备锁忙计数均为 0 |
| 原厂配置 | 11 次打开，8 次传输得到末块确认、3 次只查大小。服务生成的 54 个 DATA 包共 366,010 字节，54 个均已入队。这里统计传输次数，不能推断有 8 个不同文件 |
| 临时对象 | 3 次写请求，`server_check.txt` 和 `mcfg.tmp` 各完成 1 次。后者还有 2 次读请求，其中 1 次对象尚不存在、1 次只查大小。没有完整内容读回。第 14.051 秒仍有 1 个会话活动，第 16.070 秒已过期 |
| 卡槽 | 第 45.092 秒开始采样。5 组物理双空，5 组逻辑双 `no_atr` 且无应用 |
| 工作模式 | 第 45.247、47.499、52.748、55.097、60.338 秒均为 [5，正在关闭](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-dms.h#L170-L197)。21 次 QMI 请求均获回复 |
| 网络状态 | 第 52.828、61.609 秒均为 [2，未注册且正在搜索](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-nas.h#L558-L575)。未报告制式。两次信号查询报 74，两次强度查询均为 0 个读数 |
| 主动操作 | 工作模式未满足，未请求开启无线电或主动搜网。程序中的 `unconfirmed_empty` 是卡槽和模式的联合判断，单独的物理空槽证据有效 |

[合成回放](../tests/test_alioth_cellular_radio_flow_replay.py)构造了六种时序，每种都与四次快照的 52 项整数计数一致。仅凭这些计数无法确定第二次写入是否收到数据、对端意图或超时原因，也无法把临时对象超时与模式 5 建立因果联系。原厂配置传输已经结束，模式值只代表 DMS 返回的状态，不等于 AMSS 已停止。NAS 状态也不能充当测量值或主动搜网结果。

[同款 K40 的另一份实现](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/devices/redmi-k40/overlays/xnu/files/bsd/dev/alioth_mdm.c#L4098-L4133)在模式 5 时请求临时低功耗，再按模式处理上线。该移植使用不同的初始化步骤。第七轮没有尝试任何模式设置。

## 第八轮无卡上线

[本轮](../tests/fixtures/k40-x55-radio-power.json)从第 7 秒开始采样，加入一次[标准临时低功耗请求](../cellular/radio/QMI.zh-CN.md#临时低功耗与在线复核)。每次动作前都取得连续两组物理双空、逻辑双 `no_atr` 且无应用、相同模式的样本。六次观察均未报告限制。随后紧接一次注册查询。程序和驱动都限制这三个动作各最多一次。

| 第几秒 | 观测 |
| --- | --- |
| 7.043、9.093 | 两次模式均为 `shutting_down`，随后 NAS 报告 `searching` |
| 9.112 | 事务 8，临时低功耗请求成功 |
| 11.166、14.266 | 两次模式均为 `low_power`，随后 NAS 报告 `not_registered` |
| 14.353 | 事务 16，标准在线请求成功 |
| 16.453、21.560 | **两次模式均为 `online`**。第 21.573 秒 NAS 报告 `searching`，未报告制式 |
| 21.794 | 事务 24，首次标准 NAS 搜网收到 [70，操作无效](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-errors.h#L289-L295)。没有有效列表，网络条数未知 |
| 22.816 至 22.975 | 仍为 `searching`。信号查询报 74，强度查询无有效读数 |

27 个请求全部有匹配回复，[程序回放](../tests/test_alioth_cellular_radio_power_probe.py)用合成应答复现了全部决定。搜网错误回复与开启成功回复相隔 7.441 秒。请求沿用 [qmicli 的空参数格式](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/qmicli/qmicli-nas.c#L5038-L5056)，没有指定制式或运营商。错误 70 本身不能确定原因。

第七、八轮的原厂文件、临时对象和流控最终计数完全一致，两次均有一个临时会话过期。这个现象未阻止第八轮上线。两轮改变了采样时间和模式请求，无法把效果归因于单一因素。

## 第九轮读到无卡信号

[这次临时启动](../tests/fixtures/k40-x55-radio-dwell.json)在两个物理槽均为空时读到了 **LTE RSSI −52 dBm 和 RSRP −78 dBm**。两个信号接口相隔 70 毫秒报告相同的 RSSI。NAS 在搜网前后均报告 LTE，注册状态为 `searching`。主动搜网仍返回错误 70，没有提供网络列表。

与第八轮比较，内存镜像、三份模块、原厂文件集合以及最终文件和流控计数均一致。[手机程序](../cellular/radio/bundle_power.py)只在最后一轮采样前多等 60 秒。进入等待前清空上轮空槽证据，等待期间继续检查供电、温度、AMSS 和控制服务。随后两组采样仍须各自确认逻辑空槽相容、物理双空、在线且未报告限制。27 次请求的顺序和参数保持不变。

| 第几秒 | 观测 |
| --- | --- |
| 7.055、9.091 | 两次报告 `shutting_down`，随后 NAS 报告 `searching`，未给出制式 |
| 9.110 | 临时低功耗请求成功 |
| 11.161、14.266 | 两次报告 `low_power`，随后 NAS 报告 `not_registered` |
| 14.357 | 在线请求成功 |
| 76.482、81.669 | 两次报告 `online`，双空槽复核通过 |
| 81.752 | 搜网前的服务状态为 `searching` 和 `lte` |
| 81.769 | 第 24 个事务，标准主动搜网返回 `70 InvalidOperation`。网络条数未知 |
| 82.863 | 搜网后的服务状态仍为 `searching` 和 `lte` |
| 82.948 | 第 26 个事务，NAS Get Signal Info 报告 LTE RSSI −52 dBm、RSRP −78 dBm |
| 83.018 | 第 27 个事务，NAS Get Signal Strength 报告 LTE RSSI −52 dBm |

以下时间差从在线设置成功的回复算到相应查询的回复，包含程序等待、调度和命令处理时间。

| 观测项 | 第八轮 | 第九轮 |
| --- | ---: | ---: |
| 第一次回读在线 | 2.100 秒 | 62.125 秒 |
| 搜网返回错误 70 | 7.441 秒 | 67.412 秒 |
| 信号信息 | 8.546 秒，错误 74 | 68.591 秒，两个有效值 |
| 兼容强度查询 | 8.622 秒，无有效读数 | 68.661 秒，一个有效值 |

[接收功率和搜网](../cellular/radio/QMI.zh-CN.md#无卡搜网结果的解释)分开验收。两个接口由同一基带提供，均使用默认空参数。旧接口的摘要未区分主值与列表。短时观测可以确认本机在这个时刻收到了 LTE 信号，不能确定最短等待时间、覆盖稳定性、运营商、注册或移动数据可用性。两轮各一次，尚无法确定搜网失败的原因。

[记录核对](../tests/test_alioth_cellular_radio_record.py)逐项检查时序、结果和恢复状态。[合成回放](../tests/test_alioth_cellular_radio_power_probe.py)复现了 27 次查询的摘要和最终判断。[ARM64 libqmi 对照](../tests/test_alioth_cellular_radio_qmi.py)用同样的两个数值构造示例，未保存或还原原始报文。

## 第十轮信号格

[本轮记录](../tests/fixtures/k40-x55-radio-status.json)沿用第九轮的内存镜像、三份模块、原厂文件集合和供电监测。最后四个请求改为信号信息、服务状态、信号信息、兼容强度查询。全程没有发出主动搜网、注册、拨号和建立数据连接请求。第十轮的文件服务和流控最终计数与第九轮一致。

| 运行秒数 | 观测 |
| ---: | --- |
| 2.484 / 4.525 | 首次达到 AMSS，随后连续稳定超过 2 秒 |
| 3.987 | 同一目标首次同时提供 UIM、DMS 和 NAS |
| 9.135 / 14.378 | 两次确认物理双空且逻辑无应用，先请求临时低功耗。重新复核后请求在线，两次请求都成功 |
| 76.568 / 81.819 | 延时后重新确认两组双空槽与在线状态 |
| 81.908 / 81.922 | NAS 报 LTE 搜索中，第一份读数 RSRP −90 dBm、RSSI −68 dBm |
| 90.033 / 90.048 | NAS 仍报 LTE 搜索中，第二份读数与第一份相同 |
| 90.064 | 兼容接口也读到 RSSI −68 dBm |
| 98.084 | 两份测量均已发布并收到绘制回执，状态目录已清除，文件服务给出最终计数 |

[手机信号接口](X55_STATUS.zh-CN.md)只传递短时接收状态。两个回执均匹配对应序号、采样时间和按功率计算的格数。界面端按帧完成后回报，不采集屏幕，未确认实际面板亮度、用户是否看到或长期信号稳定性。所有 27 次请求都有成功回复，最后确认的状态为未注册。与第九轮的不同功率属于不同时刻的样本，无法用来判断取消搜网对信号的影响。

## 前五轮为何更改文件服务公告

[同板实现](https://github.com/qianxiao1234/alioth-mainline/blob/c15090c264703e5777f3865605e6abfe1f2d498a/alioth/tqftpserv-sdx55/tqftpserv.c#L958-L966)按版本 1、实例 3 公布服务 4096。[libqrtr](https://github.com/linux-msm/qrtr/blob/master/lib/qrtr.c#L97-L111)将两者组合为 `(instance << 8) | version`，得到 `0x301`。[小米 Apollo](https://github.com/royka1/Xiaomi-Apollo-pmOS-packages/blob/4c52c8bc8f8bd23a0e31dcd944a15f838777c3e2/tqftpserv-sdx55/tqftpserv.c#L977-L983)使用版本 3、实例 0，[小米 Psyche](https://github.com/C4i-0825/psyche-hmos/blob/1b1540573278b62d9cedaa7a54ad96554d33c4a9/tools/psyche_tqftpserv.c#L33-L38)也使用完整字段值 `0x003`。第三轮只公布后一种取值。

从第二轮起均在手机本地只读核对了当前槽 `image/modem_pr` 的 338 个文件，共 38,698,738 字节。[只读文件服务](../cellular/radio/PR_SERVICE.zh-CN.md)先累计读取请求 `rrq`，再判断路径与权限。拒绝计数既可能包含写请求，也可能包含越界读取。第三至五轮的 `rrq` 均为 0，`denied` 分别为 15、15、17，可辨认出合计 47 次写请求。驱动和用户态均拒绝写入。没有记录文件名、内容或对端地址，无法判断请求目标、用途或相互关系。前五轮启用文件服务时的 `pr_opened`、`data_bytes` 和 `completed` 都为 0。

[魅族 18X](https://github.com/meizu-m2172-mainline/tqftpserv/commit/43ecec1b5dcf28fdf06fd5dc5c1b37686a9384a4)与[小米 Apollo](https://github.com/royka1/Xiaomi-Apollo-pmOS-packages/commit/f41dac918bf66049e2ad2340d15a475e953591ea)的 SDX55M 移植曾记录过配置文件读取失败伴随错误 52。第三至五轮本机已能与文件服务通信，但用户态没有观察到任何读请求。不能据此断定离线由缺少配置、拒绝写入或空槽引起。电脑上已用[固定参考件分段回读全部 338 个文件](../cellular/radio/PR_FILES.zh-CN.md#配置读取回放)，完成每个文件的摘要核对。

[同款 K40 的移植记录](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/docs/alioth/status.md#L51)报告了无卡在线。[该机型的驱动说明](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/devices/redmi-k40/overlays/xnu/files/bsd/dev/alioth_mdm.c#L2035-L2049)另有两项线索。基带会写入、读回 `/readwrite/mcfg.tmp` 与 `/readwrite/server_check.txt`，也会请求 `modem_pr` 下的配置。对方的系统和服务实现不同，不能据此认定本机的写请求也针对这两个对象，或读回它们就能上线。

[第二至五轮试验驱动](../cellular/radio/pr-transport.h)先入队，再按当前会话令牌交付。合成回放中，拒写答复已发送、旧令牌尚未释放时，同一来源端口新发起的读请求可能随旧令牌失效。换端口或等释放后再请求均成功交付。既有日志不区分这些阶段，无法确认真机是否遇到了这个时序。

[另一款使用外置 SDX55 的手机](https://github.com/darknagel/oneplus-instantnoodlep-nura-unofficial/blob/a61c8f2ad48324c0931787eedcfacf9a2da43852/modem/README.md#L8-L12)曾在无卡时上线。该设备使用自己的固件、配置和文件服务，不能据此判断 K40 能否上线，也不能复用其专属文件。K40 试验的启动文件和配置目录均来自同一台手机的同一槽。

## 运行边界和恢复

- 独立的 [IPCR 客户端](../cellular/radio/alioth_ipcr.c)只绑定设备树和板型匹配的试验通道 20/21。没有加入系统 QRTR、创建移动数据通道或启动 ModemManager。文件服务的只读限制不代表整个试验只有读操作，从第二版起另有受条件约束的无线电请求。
- 本机 EFS 与 DDR 副本限于手机上的受限内存，未传回电脑、未解析身份或写回。原厂配置访问限于[核对过的原厂文件](../cellular/radio/PR_FILES.zh-CN.md)。公开记录只含阶段、计数、状态、制式、接收功率、供电和公共构建或文件集合摘要，不保留原始 QMI 报文。没有独立测量射频活动。
- 每次均已恢复固件查找路径并卸载临时目录，再正常重启。前九轮于 2026-12-28 的 07:54:40、08:19:20、08:31:19、10:04:28、10:24:51、10:49:06、11:56:17、12:19:13、12:49:10 UTC，第十轮于 2026-12-29 的 02:42:12 UTC 核实日用 B 槽、power4、`boot_b` 起始 30,085,120 字节的摘要、120 Hz initramfs、PCIe2 关闭、试验目录和模块均不存在。未刷分区或切槽。没有将实验驱动安装到日用系统。

## 从源码复核

Linux 主机上只需 Python 3.11 或更新版本、C 编译器、Linux UAPI 头文件和 GNU patch。下面两条命令不会连接手机。第一条运行可移植的主机测试，第二条只核对各轮记录与实际源码、候选摘要及恢复证据。

```sh
python3 -IB scripts/test-alioth-x55-source.py
python3 -IB tests/test_alioth_cellular_radio_record.py -v
```

以下步骤仅适用于已有锁定的两套 Linux 7.2.0 内核树、工具链、镜像、参考件和 ARM64 虚拟机缓存的完整工作区。每个控制模块变体分别在两份内核上构建，使用日用和重编的 MHI 核心各回放一次。虚拟机无盘、无网、没有手机直通，合成回放无法代替实机验收。

```sh
python3 -IB scripts/verify-alioth-candidates.py x55-radio x55-radio-pr x55-radio-iid3 x55-radio-tray x55-radio-ram x55-radio-flow x55-radio-power
unshare --user --map-current-user --net -- python3 -IB cellular/radio/build_ram.py --check
unshare --user --map-current-user --net -- python3 -IB cellular/radio/build_flow.py --check
unshare --user --map-current-user --net -- python3 -IB cellular/radio/build_power.py --check
unshare --user --map-current-user --net -- env ALIOTH_X55_E2E=1 python3 -IB -Werror -m unittest discover -s tests -p 'test_alioth_cellular_radio*.py' -v
```
