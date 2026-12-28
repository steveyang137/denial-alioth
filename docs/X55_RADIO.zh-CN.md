# Redmi K40 无卡试验记录

**2026-12-28，外置 X55M 已通过 Linux 读出两个物理卡槽均为空。实际插卡识别和搜网仍未验证。** 主机收到 58 份与事务匹配的 QMI 回复，三轮中工作模式始终为 `offline`。物理空槽信息和逻辑卡错误需要分别显示。日用系统仍关闭 PCIe2，不能通过这套试验驱动上网。

## 三次独立的临时启动

同一台国行 K40，两个卡槽均由机主取空。每次均使用此前[进入 AMSS 的内存镜像](X55_START.zh-CN.md)，从执行 PCI 模块加载命令前开始计时。时间为手机单调时钟第一次采到该结果的时刻，包含调度与采样延迟。AMSS 列要求运行态、执行环境事件、传输完成记录以及运行和控制通道都符合预期。服务列要求唯一的目标节点同时有 UIM、DMS、NAS。两列均满足稳定时间后才会发查询。

| 内存启动时间（UTC）和脱敏记录 | 原厂文件服务公告字 | AMSS | 三项服务到齐 | 匹配的回复 | 文件请求 |
| --- | --- | ---: | ---: | ---: | --- |
| [07:51:30](../tests/fixtures/k40-x55-radio.json) | 未提供 | 2.548 秒 | 34.633 秒 | 16/16 | 没有文件服务 |
| [08:16:26](../tests/fixtures/k40-x55-radio-pr.json) | `0x301` | 2.463 秒 | 34.597 秒 | 21/21 | 读取 0 次，拒绝 0 次 |
| [08:28:54](../tests/fixtures/k40-x55-radio-iid3.json) | `0x003` | 2.520 秒 | 3.650 秒 | 21/21 | 读取 0 次，拒绝 15 次写请求 |

首次只查逻辑卡状态。后两次增加物理卡槽查询、离线原因解码和只读文件服务。第三次相对第二次只更改了文件服务公告中的 32 位实例字段，仍使用同样的 PCI 和 Sahara 模块。[手机端程序](../cellular/radio/bundle_iid3.py)只替换了控制模块的预期摘要。[构建脚本](../cellular/radio/build_iid3.py)先核对前版实际编译的四份控制模块源码，再改变 `pr-transport.h` 中的一行。52 字节公告只有偏移 40、41 的字节发生变化。[回放](../tests/test_alioth_cellular_radio_iid3.py)逐字段对照公告，覆盖收到请求、拒绝写入和流控。

最后两轮的服务到齐时间相差 **30.947 秒**，AMSS 时间只相差 57 毫秒。这是各一次实测。没有测量冷启动成功率，也不能由此推断开启了射频或加载了运营商配置。

## 卡槽、工作模式和信号

| 项目 | 读到的结果 | 结论边界 |
| --- | --- | --- |
| 物理槽 `UIM 0x0047` | 第二轮 5 组双空。第三轮 4.724 秒两槽均未知，6.777 秒起连续 4 组双空 | 10 组中 9 组明确报告双空。首次尚未报告有效状态的一组单列 |
| 逻辑卡 `UIM 0x002f` | 第一轮 5 组双错误。第二轮 5 组双 `no_atr`。第三轮首组未知、随后 4 组双 `no_atr` | 第一轮未保留具体错误原因。没有实际 SIM，无法验收插入、读卡、PIN 状态或应用就绪 |
| 工作模式 `DMS 0x002d` | 三轮各 5 次 `offline`。后两轮都没有报告离线原因和硬件限制字段 | 无法确定离线根因。缺少可选字段也无法据此排除限制 |
| 服务状态 `NAS 0x0024` | 共 6 次未注册，未报告无线制式 | 没有主动注册或选择运营商 |
| 信号 `NAS 0x004f` 和强度 `0x0020` | 前者 6 次都返回 QMI 错误 74，后者 6 次都没有可用测量值 | 无有效 dBm 读数。无法判断周围有多少网络、信号强弱或覆盖情况 |
| 主动操作 | 三轮 `scan_sent=false`，具有开启请求能力的两轮均为 `enable_sent=false` | 实际开启无线电请求 0 次，搜网请求 0 次。没有取得搜网结果 |

[libqmi 的物理卡枚举](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-uim.h#L470-L485)把未知、空槽和有卡分开。[逻辑卡错误](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-uim.h#L251-L258)中的 `no_atr` 表示没收到卡的复位应答。按 [ETSI TS 102 221 第 6.2 节](https://www.etsi.org/deliver/etsi_ts/102200_102299/102221/17.04.00_60/ts_102221v170400p.pdf#page=36)，这是通信阶段的观测，原因可能不止一种。读取物理空槽不应依赖这个错误值。错误 74 表示[请求的信息不可用](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-errors.h#L296-L311)。

[后两轮的试验程序](../cellular/radio/pr_probe.py)与[内核检查](../cellular/radio/pr-gates.h)都要求连续两组逻辑卡、物理槽和工作模式满足条件。状态未知、无 ATR 或限制标志都不能用于放行。`empty_confirmed` 在这里表示完整的联合判据，物理槽结论单独看 `phase=physical`。正常开启请求上限为一次。即使应答成功，也须重新采样并确认在线，才能尝试一次搜网。详见 [QMI 数据格式](../cellular/radio/QMI.zh-CN.md)和[补充判据](../cellular/radio/REASONS.zh-CN.md)。

## 为什么更改文件服务公告

[同板实现](https://github.com/qianxiao1234/alioth-mainline/blob/c15090c264703e5777f3865605e6abfe1f2d498a/alioth/tqftpserv-sdx55/tqftpserv.c#L958-L966)按版本 1、实例 3 公布服务 4096。[libqrtr](https://github.com/linux-msm/qrtr/blob/master/lib/qrtr.c#L97-L111)将两者组合为 `(instance << 8) | version`，得到 `0x301`。[小米 Apollo](https://github.com/royka1/Xiaomi-Apollo-pmOS-packages/blob/4c52c8bc8f8bd23a0e31dcd944a15f838777c3e2/tqftpserv-sdx55/tqftpserv.c#L977-L983)使用版本 3、实例 0，[小米 Psyche](https://github.com/C4i-0825/psyche-hmos/blob/1b1540573278b62d9cedaa7a54ad96554d33c4a9/tools/psyche_tqftpserv.c#L33-L38)也使用完整字段值 `0x003`。第三轮只公布后一种取值。

两轮均在手机本地只读核对了当前槽 `image/modem_pr` 的 338 个文件，共 38,698,738 字节。[只读文件服务](../cellular/radio/PR_SERVICE.zh-CN.md)先累计读取请求 `rrq`，再判断路径与权限。拒绝计数既可能包含写请求，也可能包含越界读取。第三轮 `rrq=0`、`denied=15`，所以可辨认出 15 次写请求，可能包含重复请求。驱动和用户态均拒绝写入。没有记录文件名、内容或对端地址，无法判断请求目标、用途或相互关系。两轮 `pr_opened`、`data_bytes` 和 `completed` 都为 0。

这说明第三轮公告后确实发生过文件服务通信，尚无证据表明基带取用了 `modem_pr` 中任何配置。仅凭这些统计无法确定工作模式为何离线。后续应先在有条件时独立验证插卡识别，保留原有写保护和联网条件。

## 运行边界和恢复

- 独立的 [IPCR 客户端](../cellular/radio/alioth_ipcr.c)只绑定设备树和板型匹配的试验通道 20/21。没有加入系统 QRTR、创建移动数据通道或启动 ModemManager。文件服务的只读限制不代表整个试验只有读操作，后两版另有受条件约束的无线电请求。
- 本机 EFS 与 DDR 副本限于手机上的受限内存，未传回电脑、未解析身份或写回。文件服务仅可读取[核对过的原厂文件](../cellular/radio/PR_FILES.zh-CN.md)。公开记录只含阶段、计数、状态、供电和公共构建或文件集合摘要，不保留原始 QMI 报文。没有独立测量射频活动。
- 三次均已恢复固件查找路径并卸载临时目录，再正常重启。分别于 07:54:40、08:19:20、08:31:19 UTC 核实日用 B 槽、power4、`boot_b` 起始 30,085,120 字节的摘要、120 Hz initramfs、PCIe2 关闭、试验目录和模块均不存在。未刷分区或切槽。没有将实验驱动安装到日用系统。

## 从源码复核

Linux 主机上只需 Python 3.11 或更新版本、C 编译器、Linux UAPI 头文件和 GNU patch。下面两条命令不会连接手机。第一条运行可移植的主机测试，第二条只核对三轮记录与实际源码、候选摘要及恢复证据。

```sh
python3 -IB scripts/test-alioth-x55-source.py
python3 -IB tests/test_alioth_cellular_radio_record.py -v
```

以下步骤仅适用于已有锁定的两套 Linux 7.2.0 内核树、工具链、镜像、参考件和 ARM64 虚拟机缓存的完整工作区。每个控制模块变体分别在两份内核上构建，使用日用和重编的 MHI 核心各回放一次。虚拟机无盘、无网、没有手机直通，合成回放无法代替实机验收。

```sh
python3 -IB scripts/verify-alioth-candidates.py x55-radio x55-radio-pr x55-radio-iid3
unshare --user --map-current-user --net -- python3 -IB cellular/radio/build_iid3.py --check
unshare --user --map-current-user --net -- env ALIOTH_X55_E2E=1 python3 -IB -Werror -m unittest discover -s tests -p 'test_alioth_cellular_radio*.py' -v
```
