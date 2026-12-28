# K40 卡槽状态与信号的 QMI 判据

[编解码器](qmi.py)只生成和接收 QRTR 内的 QMI 服务消息。它不会打开设备、选择网络或自行发起请求。外层负责确认消息来自目标基带和正确的服务端口，并决定是否允许搜网。以下消息均使用 7 字节请求头，长度字段为零，不带 QMUX 前缀。响应须匹配消息号、事务号、响应标志和数据长度。重复 TLV、截断、结果码矛盾或结构不符会中止解析。

| 试验项 | 服务 | 消息号 | 能证明什么 |
| --- | --- | --- | --- |
| `card` | UIM 11 | `0x002f` | 传统双卡状态、SIM/USIM 应用就绪或锁定。没有发送 PIN、读文件或获取卡号的请求 |
| `mode` | DMS 2 | `0x002d` | 基带报告的工作模式。在线模式不代表已驻网 |
| `serving` | NAS 3 | `0x0024` | 注册状态和无线制式。搜索中不代表已有信号 |
| `signal` | NAS 3 | `0x004f` | 各制式信号读数，保留 RSSI、LTE/NR 的 RSRP |
| `strength` | NAS 3 | `0x0020` | 兼容旧固件的强度读数，不设置额外请求掩码 |
| `scan` | NAS 3 | `0x0021` | 标准可见网络搜索返回的条目数和制式。属于一次主动搜索，可能有射频活动 |

## 解读结果

- **空槽**。只认 UIM 明确报告的 `absent`。没有卡数组或数组为空时返回空列表。上电期间，卡状态可能暂时无效，若响应含有效性字段 `0x12`，对应位为零的槽一律返回 `unknown`。这项可选字段见 [Telit LM940 QMI 参考手册 80545ST10798A r1 第 9.2.2 节](https://www.scribd.com/document/381746890/Telit-LM940-QMI-Command-Reference-Guide-r1)，仅用于解释标准 UIM 响应。报告顺序不能证明卡托的物理编号。
- **有卡**。`present` 表示报告有卡，尚缺 SIM/USIM 应用就绪证据。`initializing`、`locked`、`ready` 分别表示应用正在初始化、需解锁、应用已就绪。另有 `error` 和 `unknown`。即使错误原因是可能已拔出，也不会记成空槽。多应用时优先报告 SIM/USIM 故障或受限状态。仅有 ISIM 就绪不能确认 USIM 就绪。不会输出应用标识、重试次数或原始消息。
- **信号**。用整数 dBm 表示有效的 RSSI 和 RSRP。本试验保守地只接受 −125 < RSSI < −30 和 −140 ≤ RSRP ≤ −44。参考 [ModemManager 1.24.2 的信号处理](https://github.com/linux-mobile-broadband/ModemManager/blob/1.24.2/src/mm-broadband-modem-qmi.c#L1251-L1368)，这里把 RSSI 过滤范围统一用于各制式。边界外的真实弱信号也可能被忽略。空字典表示没有通过校验的读数。RSRQ 和 SNR 不作为接收功率。旧接口的无符号 RSSI 幅值需要取负，[qmicli 的 5G 无效值与旧接口处理](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/qmicli/qmicli-nas.c#L489-L703)可供对照。
- **搜索**。`count` 是返回的网络信息条目数，同一运营商可能重复。只保留制式集合，跳过网络代码、状态标记和名称内容。没有条目字段时 `count` 为 `None`，明确返回空列表才是零。若附有搜索状态，只有成功才保留结果。中止、链路失败或未知状态均丢弃部分列表。固件未附搜索状态时另标 `unreported`。超时和 QMI 失败不能算作零条结果。参考 [qmicli 标准网络搜索](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/qmicli/qmicli-nas.c#L4630-L4648)，它允许省略网络制式筛选参数。

## 无卡搜网结果的解释

从 [radio-tray](tray_probe.py) 起，先后各读一次信号和强度，在此期间按条件尝试一次标准 [NAS Network Scan](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L628-L694)。`count` 是返回的网络条目数，同一运营商可能出现多次。`radios` 仅列出已识别的制式。缺失或没有识别出的制式记作 `unreported`。缺少条目数组或条目数为零却有非空制式数组时，记作 `inconsistent`，计数留空。超时、失败、超过驱动单条回复 2047 字节上限等情况都不表示零覆盖。普通阻塞式搜网不能保证发现 5G，参见 [ModemManager 的说明](https://github.com/linux-mobile-broadband/ModemManager/blob/main/src/mm-shared-qmi.c#L4801-L4815)。

功率只取独立测量消息报告的有效 dBm 字段。`readings=0` 表示没有可用读数。新版对 `0x004f` 的 TD-SCDMA 单字节字段 `0x15` 按 [qmicli 的 RSCP 解释](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/qmicli/qmicli-nas.c#L518-L585)，不再记作 RSSI。旧版本源码和摘要保留以便复查。

## 离线复核

消息号与字段布局核对了 libqmi 1.38.0 的 [UIM](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-uim.json#L19-L92)、[DMS](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-dms.json#L448-L465)、[NAS 强度及网络搜索](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L505-L678)、[NAS 注册状态](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L731-L759)和 [NAS 信号](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L3777-L3869)定义。

从仓库根目录执行第一条命令即可运行[合成数据测试](../../tests/test_alioth_cellular_radio_qmi.py)。第二条命令还需要本仓的 Linux 构建缓存、ARM64 系统底包、用户和网络命名空间及 QEMU。该项在隔离环境中调用底包的 libqmi 1.38.0，逐字节对照六种请求与合成响应，并核对库解析出的字段。两条命令都不连接手机。实际有卡识别、网络注册、信号和射频状态须独立实测。

```sh
python3 -IB tests/test_alioth_cellular_radio_qmi.py -v
ALIOTH_X55_E2E=1 python3 -IB tests/test_alioth_cellular_radio_qmi.py -v
```
