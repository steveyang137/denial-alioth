# K40 的两个临时配置对象

[同款 K40 的移植记录](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/docs/alioth/status.md#L51)报告了无卡上线。[其文件服务说明](https://github.com/xiongnemo/hakios-alioth/blob/9bba4d7de9c6ad280324e53bcbc0d3d8bab4271d/devices/redmi-k40/overlays/xnu/files/bsd/dev/alioth_mdm.c#L2035-L2049)记录了两个先写后读的对象和后续配置请求。前五轮 K40 试验中，用户态共拒绝了 47 次写入，未记录请求路径。用另一个独立候选来验证这两个对象是否出现在本机启动过程中。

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

## 离线复核

在仓库根目录执行 `python3 -IB scripts/test-alioth-x55-source.py -v`。其中[旧版交接时序对照](test-pr-handoff.c)保留旧结果。[新传输测试](test-ram-transport.c)复用四个时序，另将 Python 生成的应答送入实际 C 回调，校验队列、块号、来源和逐字节回读。完整工作区还可在隔离网络中执行 `python3 -IB cellular/radio/build_ram.py --check` 核对双内核构建和四次无盘回放。真实硬件观测单列于[无卡试验记录](../../docs/X55_RADIO.zh-CN.md)。
