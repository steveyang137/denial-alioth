# K40 X55M 的只读 modem_pr 服务

[pr_service.py](pr_service.py) 只处理基带发来的 TFTP 请求。它没有套接字、命令行入口或文件打开接口，也不会设置 DMS 工作模式、写分区或触发搜网。

## 要验证的假设

[同板的 tqftpserv-sdx55](https://github.com/qianxiao1234/alioth-mainline/blob/c15090c264703e5777f3865605e6abfe1f2d498a/alioth/tqftpserv-sdx55/tqftpserv.c#L958-L966) 发布 QRTR 服务 4096、版本 1、实例 3。按 [libqrtr 的编码](https://github.com/linux-msm/qrtr/blob/master/lib/qrtr.c#L94-L130)，公告中的实例字段为 `0x301`。内核负责隔离通道、服务公告、端口和会话令牌。Python 只接收 TFTP 载荷，操作码、块号和错误码都按大端读取。

[第二至五轮无卡试验](../../docs/X55_RADIO.zh-CN.md)中，完整字段为 `0x301` 时没有请求到达用户态。第三轮只将其改为 `0x003`，UIM、DMS 和 NAS 首次同时可用的时间由 34.597 秒缩短至 3.650 秒。第四、五轮保留 `0x003`，在 3.578、3.607 秒发现三项服务。第三至五轮分别拒绝 15、15、17 次写请求。用户态未收到 RRQ，没有发送文件内容。未能据此确定离线原因。另见[固定参考件的全量读取回放](PR_FILES.zh-CN.md#配置读取回放)。

[第六轮](RAM_SERVICE.zh-CN.md)用派生类单独处理两个手机内存对象，保留这里的原厂文件读取逻辑。原厂配置有 5 次传输完成，另有 1 次只查大小和 1 个未完成会话。[第七轮](../../docs/X55_RADIO.zh-CN.md#第七轮确认流控格式)至[第九轮](../../docs/X55_RADIO.zh-CN.md#第九轮读到无卡信号)每轮收到 6 次有效的双控制端口确认，8 次原厂传输和 3 次大小查询均完成。

## 读取范围

`PrService(reader, files)` 接收 [pr_files.py](pr_files.py) 校验后的只读索引。参考[同板路径定义](https://github.com/qianxiao1234/alioth-mainline/blob/c15090c264703e5777f3865605e6abfe1f2d498a/alioth/tqftpserv-sdx55/translate.c#L22-L28)，仅接受以下四个前缀。前缀和相对名均按 ASCII 忽略大小写。

```text
/readonly/firmware/image/modem_pr/
/readonly/firmware/modem_pr/
/readonly/vendor/firmware_mnt/image/modem_pr/
/readonly/vendor/firmware/modem_pr/
```

去掉前缀后的键须完整匹配索引，禁止空段、点段、反斜杠和非 ASCII 字符。拒绝写请求和其他目录。文件名只参与索引查找。只查大小时不会调用 `pr_read`。开始发送数据前，`pr_read` 会在一次整文件校验中取出指定区间。校验失败、I/O 错误或返回长度不符会关闭所有会话并抛出 `ValueError`，外层须停止本次试验。

每个会话在本机受限内存中保留一个已校验区间，最多 4 MiB。8 个会话最多保留 32 MiB，另有校验和组包的临时内存。结束会话时移除引用，外层退出时调用 `close()`。整个试验禁止持久化或向主机导出载荷、路径和对端错误文本。

## 请求与应答

`handle(session, packet, now)` 接受内核分配的 1 至 8 号令牌、单条消息和单调时钟秒数。按顺序处理返回的列表。非空元素只可能是 DATA、OACK 或 ERROR。末尾的 `b''` 通知内核释放令牌，不能发给基带。空列表表示忽略过时的 ACK。外层还需定期对 `expire(now)` 返回的令牌执行相同释放操作。

- 只接受 `octet`。RRQ 最长 512 字节，未协商时直接发送 512 字节以内的第一个块。协商时只在 OACK 回显接受的选项，等待 ACK 0 再取数据。未知选项忽略，重复选项拒绝。参考 [RFC 1350](https://www.rfc-editor.org/rfc/rfc1350.html) 和 [RFC 2347](https://www.rfc-editor.org/rfc/rfc2347.html)。
- `tsize=0` 查询完整大小。`seek` 设置起点，`rsize` 指定正数长度，省略时一直读到文件尾。超出文件范围的请求在取数据前拒绝。参考 [RFC 2349](https://www.rfc-editor.org/rfc/rfc2349.html) 和[同板读取选项](https://github.com/qianxiao1234/alioth-mainline/blob/c15090c264703e5777f3865605e6abfe1f2d498a/alioth/tqftpserv-sdx55/tqftpserv.c#L347-L411)。
- `blksize` 最多协商到 8192 字节。`wsize` 或 `windowsize` 默认 1，最多 4，一批最多 4 个 8196 字节的包。确认窗口内的连续块后，从下一个块开始发送。读区间长度恰好是块大小的整数倍时，末尾补一个只有头的 DATA。若需要超过 65535 个块则拒绝协商。参考 [RFC 2348](https://www.rfc-editor.org/rfc/rfc2348.html) 和 [RFC 7440](https://www.rfc-editor.org/rfc/rfc7440.html)。
- `timeoutms` 范围为 1 至 255000 毫秒，默认 1000。空闲回收时间取该值的三倍，限制在 1 至 30 秒内。重复的相同 RRQ 或重复确认当前进度会重发当前应答，连续最多三次，不延长截止时间。没有定时主动重传。
- 收到对端 ERROR 后仅释放对应会话。按 [tqftpserv 启动示例](https://github.com/linux-msm/tqftpserv/blob/master/README.md#L36-L45)，查询大小的 OACK 后收到错误码 9 视为查询结束。其他 ERROR 记为取消。

## 离线复核与统计

从仓库根目录运行[合成回放](../../tests/test_alioth_cellular_radio_pr_service.py)。测试包含真实读取函数与模拟底层数据的组合校验，无需手机、分区或固件。

```sh
python3 -IB -Werror tests/test_alioth_cellular_radio_pr_service.py -v
```

`summary()` 仅返回整型计数供 `phase=pr` 报告。

| 字段 | 含义 |
| --- | --- |
| `rrq`、`pr_opened`、`active` | 收到的 RRQ 数（包含重发）、已接受的新会话数、当前会话数 |
| `missing`、`denied`、`invalid` | 索引未命中、拒绝访问、其他协议拒绝 |
| `data_packets`、`data_bytes`、`replayed` | 生成的 DATA 包数和净载荷字节数（包含重发）、重复请求导致的重发批数 |
| `completed`、`stat_done` | 对端已确认末块的会话数、只查大小后以错误码 9 结束的次数 |
| `cancelled`、`expired` | 其他对端 ERROR 数、空闲回收次数 |
