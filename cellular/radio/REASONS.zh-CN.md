# K40 的卡槽、离线原因和无线电状态

[扩展解码器](reasons.py)与[首次试验的 QMI 编解码器](qmi.py)共享 Python 命名空间，保留原六种查询与结果。扩展只生成字节串和解析本次事务的应答，没有设备、网络或传输入口。是否发送消息、限制尝试次数和重读状态由调用者负责。

> [第二和第三次无卡试验](../../docs/X55_RADIO.zh-CN.md)中，10 组物理槽读数有 9 组明确双空、1 组未知。同时取得的逻辑卡读数有 9 组双 `no_atr`、1 组未知。这两轮均未发出开启无线电或搜网请求。

## 为什么不能从首次记录推断无卡

首次无卡试验中，16 次请求全部收到应答。五次 UIM 查询都报告两项 `error`，五次 DMS 查询都报告 `offline`。两次 NAS 信号查询都返回 QMI 错误 74，旧强度接口也没有可用读数。原摘要没有保留卡错误原因、离线原因或原始报文，无法事后补出这些字段。机主确认取出 SIM 与基带确认空槽是两项独立证据。

[libqmi 1.38.0 错误定义](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-errors.h#L296-L311)中，74 表示请求的信息不可用，93 才表示无无线电。`qmi_details` 将 NAS 的这两个结果分别标为 `information_unavailable` 和 `no_radio`。错误 74 本身无法说明信号强弱、基带为何离线或卡槽是否为空。

## 不增加查询就能区分的原因

`qmi_details(kind, txn, payload)` 先调用原解码器核对响应标志、事务、消息号、长度和结果，再从同一份报文中补充下列可选字段。没有数据时省略字段。损坏或互相矛盾的协议结果会抛出 `ValueError`。

**卡错误**。只有 [UIM 逻辑卡状态](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-uim.json#L19-L92)有效且卡状态为 2 时，才读取对应的原因字节。输出键为 `card0_reason` 或 `card1_reason`。如果卡状态为有卡而应用状态异常，不能使用卡错误字节解释应用错误。逻辑卡状态的有效性检查沿用[原判据](QMI.zh-CN.md)。

| 原因码 | 输出 | 含义 |
| --- | --- | --- |
| 0、保留值 | `unknown` | 原因未知 |
| 1 | `power_down` | 卡处于掉电状态 |
| 2 | `poll` | 轮询出错 |
| 3 | `no_atr` | 未收到卡复位应答 |
| 4 | `voltage_mismatch` | 电压不匹配 |
| 5 | `parity` | 奇偶校验错误 |
| 6 | `possibly_removed` | 卡可能已移除 |
| 7 | `technical` | 卡报告技术故障 |
| 8 | `null_bytes` | 卡返回空字节 |
| 9 | `sap_connected` | 终端处于 SIM 接入配置模式 |

0 至 7 与 [libqmi 的 UIM 枚举](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-uim.h#L251-L258)一致。8 和 9 依据 [Telit LM940 QMI 参考手册 80545ST10798A r1 第 9.2.2 节](https://www.scribd.com/document/381746890/Telit-LM940-QMI-Command-Reference-Guide-r1)补充。所有这些原因均保留原来的 `error` 状态。即使是 `no_atr` 或 `possibly_removed` 也不能据此判空。

**离线原因**。[DMS Get Operating Mode](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-dms.json#L448-L476) 的可选 TLV `0x10` 是 16 位小端位图，仅在工作模式为 `offline` 时产生 `offline_reason`。按照 [DMS 标志定义](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-dms.h#L211-L214)，从低到高依次为主机镜像配置、PRI 镜像配置、PRI 版本不兼容和设备存储空间不足。多个原因用 `+` 连接，保留位标为 `unknown`。位图为零标为 `unspecified`，不能据此断言不存在故障。

可选 TLV `0x11` 只有一个字节，0 和 1 分别转换为 `hardware_restricted` 的假和真。省略字段表示未报告，不能当成明确的假。获取到离线原因或硬件限制后，解码器不会尝试切换状态。

## 两条独立的候选消息

1. [UIM Get Slot Status](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-uim.json#L1107-L1119) 使用服务 11 和消息号 `0x0047`，没有输入 TLV。`qmi_physical_reply` 只取[物理卡槽数组](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-uim.json#L117-L175)中的卡状态及必要的结构检查。**[物理卡状态](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-uim.h#L470-L485)的 0 表示未知，1 表示空槽，2 表示有卡。** 有卡始终保留为 `present`。只有卡状态 1、卡槽状态为有效枚举且标识长度为零时才报告 `absent`。非预期值和矛盾信息一律记为 `unknown`。跳过逻辑映射、卡号内容及额外身份字段，结果只返回 `ok` 和 `slots`。空数组、单槽或第三槽均不能确认双空槽。
2. [DMS Set Operating Mode](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-dms.json#L478-L489) 使用服务 2 和消息号 `0x002e`。`qmi_online_request(txn)` 只生成 [ONLINE](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-dms.h#L189) 这一固定模式，不接受模式参数。发送会请求开启无线电，可能导致射频活动。调用者须在获得授权、此前确认双空槽且没有故障或限制时，最多请求一次。`qmi_online_reply` 成功只返回 `{"ok": true}`。必须通过独立查询再次确认运行模式。没有提供网络注册或拨号操作。

## 空托盘和无复位应答

[ETSI TS 102 221 第 6 节](https://www.etsi.org/deliver/etsi_ts/102200_102299/102221/17.04.00_60/ts_102221v170400p.pdf#page=36)描述了卡的复位应答。空托盘时没有卡可以应答，接触不良等情况也可能没有应答。因此 `no_atr` 可以与已确认的空槽共存，独自出现时仍须保留为逻辑卡错误。

从 `radio-tray` 起，[内核判据](empty-tray.patch)与[手机端程序](tray_probe.py)分别核对以下条件。

1. 逻辑查询成功，恰好两项，每项应用数均为零，卡状态均为空卡或卡级 `error` 且原因为 `no_atr`。若报告有效性，两项都须有效。日志中的 `compatible` 仅表示这组逻辑读数与空槽相容。
2. 在同一组内另查物理卡槽，按[物理卡枚举](https://www.freedesktop.org/software/libqmi/libqmi-glib/latest/enum.UimPhysicalCardState.html)逐槽要求明确为空。再查工作模式，遇到限制或故障位停止无线电操作。连续两组满足条件才确认空槽。
3. 确认 NAS 未注册或仍在搜索，才允许按需发送一次固定的在线请求。失败或超时都不重试。搜网前重新取得两组读数，确认最后的工作模式为在线，并重读 NAS 注册状态。只有一次搜网机会，最长等 300 秒，整次试验仍限 405 秒。

[C 回放](../../tests/test_alioth_cellular_radio_tray.py)逐项改变卡状态、原因、应用数和有效标志，检查物理槽、模式限制和原始应答不变。[手机端回放](../../tests/test_alioth_cellular_radio_tray_probe.py)覆盖启动期状态不明、两组之间断开、模式切换被拒、搜网超时、供电中断和临时目录清理。

## 离线复核

从仓库根目录执行[合成测试](../../tests/test_alioth_cellular_radio_reasons.py)。第一条命令只需 Python 标准库，覆盖全部 256 个卡错误码、离线位图、硬件限制字段、短包、错配事务、物理槽状态与固定在线请求。第二条命令使用本地 ARM64 系统底包和隔离 QEMU，另与 libqmi 1.38.0 生成和解码的合成消息逐项比较。两个测试过程都没有创建调制解调器设备连接。

```sh
python3 -IB tests/test_alioth_cellular_radio_reasons.py -v
ALIOTH_X55_E2E=1 python3 -IB tests/test_alioth_cellular_radio_reasons.py -v
```
