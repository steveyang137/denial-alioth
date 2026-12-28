# K40 的两个临时配置对象

[同款 K40 的移植记录](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/docs/alioth/status.md#L51)报告了无卡上线。[其文件服务说明](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/devices/redmi-k40/overlays/xnu/files/bsd/dev/alioth_mdm.c#L2035-L2049)记录了两个先写后读的对象和后续配置请求。前五轮 K40 试验中，用户态共拒绝了 47 次写入，未记录请求路径。第六轮使用独立的内核模块验证这两个对象是否出现在本机启动过程中。

## 哪些数据可以读写

| 请求 | 处理 |
| --- | --- |
| `/readwrite/mcfg.tmp`、`/readwrite/server_check.txt` | 完整字节名区分大小写。各在手机内存中预分配 128 KiB，无文件系统路径映射。只允许同一外置基带链路上首次发起该对象写请求的节点在本次运行中访问 |
| 已校验的 `modem_pr` 目录 | 保留[只读服务](PR_SERVICE.zh-CN.md)和[整文件校验](PR_FILES.zh-CN.md)。不将临时对象添加到原厂索引 |
| 其他写请求 | 拒绝。不得以写入成功作答 |
| 原厂启动文件、本机专属 EFS 和 DDR 副本 | 仍由原启动流程按需只读提供。文件服务没有指向这些数据的索引或路径 |

[手机端程序](ram_probe.py)在使用前执行 `mlockall(MCL_CURRENT | MCL_FUTURE)`，禁用核心转储，检查进程不可转储。锁定或检查失败即停止。[内存服务](ram_service.py)仅接受字节串和令牌，不直接打开文件、网络或设备。每个对象只有一个写者。写入替换旧对象时清零整个缓冲区，写入中或中止后不可读。读取期间拒绝替换。关闭时再次清零两块缓冲区并逐字节检查。`ram_clear` 只证明这两块缓冲区的检查结果。Python 在收发阶段产生的临时副本由锁定的进程管理，随进程退出和重启释放，没有逐副本擦除证明。

## 传输与统计

- 按 [RFC 1350](https://www.rfc-editor.org/rfc/rfc1350.html) 和 [RFC 2347](https://www.rfc-editor.org/rfc/rfc2347.html) 处理二进制请求和选项。写入缺省 512 字节，按 [RFC 2348](https://www.rfc-editor.org/rfc/rfc2348.html) 协商不超过 1020 字节，另有 4 字节块头。读出每块至多 8192 字节。两个对象的窗口为 1。写入声明及实际大小分别检查，只有连续收到完整数据和末块后才可读回。重复块不会二次追加。正常结束即释放令牌。
- [驱动补丁](ram-transport.patch)对新请求和同一来源端口的旧会话分别分配令牌。第一轮交互中的同一初始请求可复用令牌。已释放传输端口的迟到分组不会递送给下一次传输。只有精确匹配的写会话才允许接收 DATA 或发送 ACK。配置接口保留 `0600`，汇总接口 `file_stats` 为 `0400`，均要求管理权限。
- 对到达本机文件服务监听端口的读、写请求分别统计 `in`、`queued`、`delivered`、`stale`，对应收到有效 QRTR 帧并识别操作码、入队、交给用户态、出队时令牌已失效。`pending` 等于入队数减去交付和失效数。`mcfg`、`check` 只统计两个精确路径命中数。`foreign` 为同名对象因来源不符被拒绝的次数。这些计数可以包含重发。
- `hello_source` 和 `file_source` 分别比较对端 HELLO 和文件请求来源与 UIM、DMS、NAS 共同目标节点。只输出同一、不同、多个、未见或未知。目标以服务公告载荷为准，不记录地址、端口或任意文件名。
- 对两个临时对象分别统计 `ram_mcfg_*`、`ram_check_*`。`wrq` 与 `rrq` 表示用户态收到请求，`written` 表示接收完末块，`read` 表示对端确认读出末块。`ram_stat_done` 表示只查大小，`ram_aborted` 表示中止，`ram_replayed` 表示重复应答，`ram_denied` 包含其他写请求和被拒的临时对象操作。`data_bytes`、`pr_opened`、`completed` 保留原厂只读语义，不汇总临时内容的长度。
- [组合脚本](bundle_ram.py)沿用[延时版本](bundle_tray.py)的控制逻辑。至少等 45 秒才开始两组采样。物理双空、逻辑状态相容、未注册、无限制才按需请求一次正常在线，之后重新检查。实际在线且复核通过时最多搜网一次，等待不超过 300 秒。没有注册、拨号或数据连接命令。

## 第六轮后的流控对照

[流控版本](build_flow.py)只替换内核中实际编译的 `pr-transport.h`。两版均在同一会话累计发到第 5 包时请求确认，达到 10 包即暂停，等待有效的 QRTR `RESUME_TX`。发送分片的 850 毫秒等待上限、文件访问范围、工作模式判据和搜网上限不变。

| 来源 | 如何处理确认 |
| --- | --- |
| [Linux 7.2 发出通知](https://github.com/torvalds/linux/blob/v7.2/net/qrtr/af_qrtr.c#L998-L1021) | 把原 DATA 源和目的对调。已有直接格式按传输端口匹配 |
| [高通 IPC Router 的控制消息](https://github.com/aosp-mirror/kernel_msm/blob/78a2a6f47bffb3d6888a089e2a4ea62e14f6c135/net/ipc_router/ipc_router_core.c#L1911-L1923)及[正文](https://github.com/aosp-mirror/kernel_msm/blob/78a2a6f47bffb3d6888a089e2a4ea62e14f6c135/net/ipc_router/ipc_router_core.c#L3246-L3270) | 两个包头端口都是控制端口，正文给出原接收者的节点与端口 |
| [K40 原厂内核](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/blob/2fdca387269615872d4ff798e8da7d33345c1338/net/qrtr/qrtr.c#L396-L424)与 [Linux 7.2 接收路径](https://github.com/torvalds/linux/blob/v7.2/net/qrtr/af_qrtr.c#L220-L237) | 按当前链路及正文中的接收者节点、端口查找流 |
| [本次补丁](flow-transport.patch) | 在保留直接格式的基础上，识别双控制端口。要求目的为本机，源节点和正文中的节点与传输一致，正文端口匹配，至少 20 字节，命令为 7，且只有一个会话已经发出确认请求并在等待 |

[分项统计](flow_probe.py)在同一次锁内快照里附加第二行。`resume_direct` 和 `resume_control` 分别统计两种已匹配的通知。`resume_other`、`resume_other_control` 包含不属于当前文件会话的消息，`resume_invalid` 表示正文长度或命令不符，`resume_ambiguous` 表示多个会话正等待同一对端的确认。`confirm_requested` 记录已入队且请求确认的包数，`tx_queued` 和 `tx_data_queued` 分别记录文件服务提交到 MHI 的包和其中的 DATA 包。后者包含两个临时对象的回读，不代表对端已确认。

`qrtr_waits`、`mhi_waits`、`lock_waits` 分别记录触及 10 包上限、MHI 队列忙和设备锁忙的回调次数。`tx_blocked` 记录最后一次重试的原因，下一次成功提交即清除。所有计数均限本次运行，不记录任何路由地址或未授权的文件名。

[合成测试](../../tests/test_alioth_cellular_radio_flow_replay.py)使用假时钟和虚构的文件长度。三种等待都能产生与第六轮相同的用户态包数和字节数。[回调测试](test-flow-transport.c)从 OACK 开始，以四块为一组，在 DATA10 的最后一个分片分别模拟三种等待，核对前 6000 字节保持不变，恢复后只提交一次。测试还覆盖重复通知、错节点、错端口和多条传输共用端口。

完整工作区可运行 `python3 -IB cellular/radio/flow_reference.py`，用[固定公开参考件](PR_FILES.zh-CN.md#配置读取回放)复核两种流控格式。[内存中的模拟对端](test-flow-reference.c)接收真实服务生成的应答分片，检查驱动发包、确认和传输结束的队列状态。两种格式各回放 338 次大小查询和 675 次分段读取，各入队 5,539 个 DATA 包和 1,013 个 OACK，893 个确认请求均匹配。重组的 38,698,738 字节通过逐文件摘要核对。该项需要本机的原厂参考件，未计入公开源码的无固件测试数。

## 第七轮的实际交接

[真机结果](../../docs/X55_RADIO.zh-CN.md#第七轮确认流控格式)中，6 次文件流控请求全部得到双控制端口确认。15 个读请求和 3 个写请求从驱动到用户态均无丢失。原厂文件 8 次实际传输和 3 次大小查询全部结束，过期的是一个临时对象会话。第八轮和[第九轮](../../docs/X55_RADIO.zh-CN.md#第九轮读到无卡信号)的文件服务及流控最终计数与第七轮一致。

`mcfg.tmp` 有两次读请求和两次写请求。按服务语义，首次读时对象尚不存在，服务返回缺失。写完一次后只完成大小查询，随后又有一次写入，未等到有效末块而过期。第二次写入在获准时会清除旧内容。缺失计数与同一时段增加的一次拒绝计数重叠，过期与中止计数也重叠。[四次快照的合成对照](../../tests/test_alioth_cellular_radio_flow_replay.py)包含第二次写入收到零个、一个或两个整块的情形，都能产生相同计数。没有观察到完整读回。不能将后一次请求视为已确认的删除操作。

## 离线复核

在仓库根目录执行 `python3 -IB scripts/test-alioth-x55-source.py -v`。其中[旧版交接时序对照](test-pr-handoff.c)保留旧结果。[新传输测试](test-ram-transport.c)复用四个时序，另将 Python 生成的应答送入实际 C 回调，校验队列、块号、来源和逐字节回读。完整工作区还可在隔离网络中执行 `python3 -IB cellular/radio/build_ram.py --check` 核对双内核构建和四次无盘回放，流控版本将命令中的 `build_ram.py` 换成 `build_flow.py`。真实硬件观测单列于[无卡试验记录](../../docs/X55_RADIO.zh-CN.md)。
