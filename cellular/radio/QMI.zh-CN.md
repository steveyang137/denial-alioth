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

[radio-tray](tray_probe.py) 在信号读取之间按条件尝试一次标准 [NAS Network Scan](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L628-L694)。`count` 是返回的网络条目数，同一运营商可能出现多次。`radios` 仅列出已识别的制式。缺失或没有识别出的制式记作 `unreported`。缺少条目数组或条目数为零却有非空制式数组时，记作 `inconsistent`，计数留空。超时、失败、超过驱动单条回复 2047 字节上限等情况都不表示零覆盖。普通阻塞式搜网不能保证发现 5G，参见 [ModemManager 的说明](https://github.com/linux-mobile-broadband/ModemManager/blob/main/src/mm-shared-qmi.c#L4801-L4815)。

功率只取独立测量消息报告的有效 dBm 字段。`readings=0` 表示没有可用读数。新版对 `0x004f` 的 TD-SCDMA 单字节字段 `0x15` 按 [qmicli 的 RSCP 解释](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/qmicli/qmicli-nas.c#L518-L585)，不再记作 RSSI。旧版本源码和摘要保留以便复查。

## 临时低功耗与在线复核

[第七轮](../../docs/X55_RADIO.zh-CN.md#第七轮确认流控格式)中，三项服务持续可用，DMS 连续 5 次报告 `shutting_down`。这只说明收到的模式值为 5。[同机型移植的 DMS 时序](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/devices/redmi-k40/overlays/xnu/files/bsd/dev/alioth_mdm.c#L4098-L4133)提供了一条可单独验证的线索。在模式 5 时先请求临时低功耗，再检查状态。该移植还有其他初始化步骤，不能从它的结果推断此处的两条标准命令足以让基带上线。

[新试验程序](power_probe.py)与[驱动](power-gates.patch)仅允许两种固定的 [DMS Set Operating Mode](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-dms.json#L477-L488) 请求。模式 1 是[临时低功耗](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-dms.h#L170-L197)，模式 6 是持久低功耗，试验不会请求后者。沿用[上一轮](RAM_SERVICE.zh-CN.md)的原厂文件只读和两个临时对象限制。没有卡槽切换、设置 PIN、选择运营商、注册、拨号或数据命令。

| 阶段 | 允许的动作 |
| --- | --- |
| 首轮连续两次模式 5 | 请求一次临时低功耗。即使设置返回成功，下一轮也必须两次实测为 1 |
| 首轮连续两次模式 1 或两次模式 3，或前一步后两次实测为 1 | 请求一次在线。设置成功后重取两组包含模式的样本 |
| 首轮两次模式 0 | 不发设置命令。手机程序仍要再取两组模式 0 和卡槽状态 |
| 复核连续两次模式 0 | 允许一次标准 NAS 搜网，最多等 300 秒。随后读注册状态、信号和强度 |

每组样本按逻辑卡、物理槽、工作模式的顺序重新查询。两个逻辑槽均须无应用且为空或 `no_atr`，两个物理槽均须明确为空。两组模式相同，基带没有报告限制，且紧接着的 NAS 注册查询须成功并明确为未注册或搜索中，才能继续。卡槽证据不足、模式不符、受限、设置失败或超时都会阻止后续设置及搜网。发现有卡或已注册直接停止。

从加载 PCI 模块前计时，首组不早于第 7 秒，还须满足 AMSS 和三项服务稳定性判据。每个设置最多等 8 秒，不重试。最长路径为三轮各 6 次卡槽和模式查询、3 次注册核对、2 次模式设置、1 次搜网、3 次末尾观测，合计 27 次。单服务未获确认的请求仍最多 10 个，若未得到足够流控确认，不能发完 12 次 UIM 请求。总监测上限仍为 405 秒。

[独立 C 测试](test-power-gates.c)检查驱动是否拒绝不合格或重复动作。[合成收发对照](../../tests/test_alioth_cellular_radio_power_wire.py)把手机库产生的请求和合成应答交给实际编译的驱动判据，覆盖 23 种时序。测试只校验两端行为，无法验证真实射频或基带接受哪种状态转换。

### 在线后的延时对照

[延时版本](bundle_power.py)校验第八轮手机程序的摘要后，只将最后一轮第一次采样前的等待从 2 秒延长到 62 秒。等待前清空旧的空槽计数和未注册判断。期间继续处理文件请求，检查 USB 供电、电池温度、AMSS 和控制服务。结束后重新采两组，仍间隔 5 秒，再查注册状态。若此时总耗时已达 90 秒，则放弃搜网，为最多 300 秒的扫描和末尾测量留足时间。未增加请求或延长总时限。

[模拟时钟测试](../../tests/test_alioth_cellular_radio_power_probe.py)覆盖等待中的文件交接、拔线、温度达到 40°C、掉线以及随后出现插卡、受限或已注册的情况。[收发对照](../../tests/test_alioth_cellular_radio_power_wire.py)同时生成两种时序，比较 23 组请求和合成应答的字节是否一致。[第九轮真机试验](../../docs/X55_RADIO.zh-CN.md#第九轮读到无卡信号)在搜网返回错误 70 后读到 LTE RSSI −52 dBm、RSRP −78 dBm。搜网前后均显示 LTE 和搜索中，未注册。

### 强度读数与可选字段

所有发出 `0x0020` 的真机试验都使用空参数。成功且 `readings=0` 只能说明没有得到通过校验的数值，无法从摘要区分字段缺失、无效值或未知制式。同一制式的主强度、强度列表和 RSSI 列表按此顺序保留首个有效读数。即使多项都有值，摘要也只计一次。

另用合成消息对照了 [libqmi 的请求掩码](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/src/libqmi-glib/qmi-enums-nas.h#L432-L457)。`0x0081` 指定 RSSI 和 LTE RSRP。ARM64 库识别了 [NAS 强度请求与回复](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L505-L626)的字段。测试把 RSSI 列表的无符号幅值 80 转为 −80 dBm，把有符号的 LTE RSRP −103 按 −103 dBm 读取。两个数字均为模拟输入。`0x004f` 和 `0x0020` 的字段号 `0x18` 含义不同，不能跨消息套用。

## 离线复核

消息号与字段布局核对了 libqmi 1.38.0 的 [UIM](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-uim.json#L19-L92)、[DMS](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-dms.json#L448-L465)、[NAS 强度及网络搜索](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L505-L678)、[NAS 注册状态](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L731-L759)和 [NAS 信号](https://github.com/linux-mobile-broadband/libqmi/blob/1.38.0/data/qmi-service-nas.json#L3777-L3869)定义。

从仓库根目录执行第一条命令即可运行[合成数据测试](../../tests/test_alioth_cellular_radio_qmi.py)。第二条命令还需要本仓的 Linux 构建缓存、ARM64 系统底包、用户和网络命名空间及 QEMU。该项在隔离环境中调用底包的 libqmi 1.38.0，逐字节对照六种请求与合成响应，并核对库解析出的字段。两条命令都不连接手机。第九轮的两个读数另有合成消息对照。实际有卡识别、网络注册、长期稳定性和射频状态仍须独立实测。

```sh
python3 -IB tests/test_alioth_cellular_radio_qmi.py -v
ALIOTH_X55_E2E=1 python3 -IB tests/test_alioth_cellular_radio_qmi.py -v
```
