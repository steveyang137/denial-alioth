# Denial · Redmi K40 (alioth) / X55M

国行 Redmi K40 在 Arch Linux ARM、Denial Mobile 和 Linux 7.2.0 下的外置基带适配记录。这里提供驱动源码、构建方法、合成回放和脱敏真机记录。已验证无卡 LTE 接收功率，尚未验证有卡注册、通话、短信或移动数据。

**[正常开机的无卡信号格](docs/X55_LIVE.zh-CN.md)** 已部署到这台 K40。首次日用内核试跑识别 X55M 后停在驱动归属检查。修订后第二次试跑三分钟取得 35 条读数。清理并验证恢复后，安装开机服务和实时信号桌面。原 B 槽 power4 普通启动后约 23 秒确认 AMSS，约 100 秒首次发布信号。随后测到 −81 dBm，对应四格带叉。第 92 至 122 条连续无缺号，间隔 5.15 至 5.17 秒。一小时后仍在更新，服务没有自动重启。单次亮屏后确认锁定状态未变，新界面进程读取了两份不同的信号文件。未截图，图标像素在离线环境核对。全程未刷分区、切槽或写回原厂数据。

## 截至 2026-12-29 的临时启动实测

| 项目 | 结果 |
| --- | --- |
| [PCIe2](docs/X55_PCIE.zh-CN.md) | 在同一次启动中两次读到外置 X55M，主号 `17cb:0306`，子系统 `17cb:010c` |
| [原厂固件启动](docs/X55_START.zh-CN.md) | 通过 BHI、Sahara，首次在 2.537 秒确认 AMSS。之后十轮无卡启动也都进入 AMSS |
| [控制通道](docs/X55_RADIO.zh-CN.md) | 十轮共 198 次 QMI 请求，181 份成功回复和 17 份错误回复。服务 4096 的公告字由 `0x301` 改成 `0x003` 后，三项控制服务到齐的时间由 34.597 秒缩短至 3.650 秒 |
| [原厂配置读取](cellular/radio/RAM_SERVICE.zh-CN.md) | 第六轮完成 5 次配置传输后等待超时。第七至十轮各匹配 6 次双控制端口流控通知，完成 8 次配置传输和 3 次大小查询 |
| SIM | 物理卡槽共采样 41 组，40 组双空、1 组未知。双空时逻辑接口报告 `no_atr`，没有收到卡的复位应答。没有测试用 SIM，插卡识别尚未验收 |
| 无卡上线 | [第八轮](docs/X55_RADIO.zh-CN.md#第八轮无卡上线)首次经临时低功耗进入在线模式，连续两次回读一致。第九、十轮复现 |
| [LTE 信号](docs/X55_RADIO.zh-CN.md#第九轮读到无卡信号) | 第九轮 RSSI −52 dBm、RSRP −78 dBm。在线后多等一分钟，两个接口相隔 70 毫秒读到相同的 RSSI |
| [Denial 信号格](docs/X55_RADIO.zh-CN.md#第十轮信号格) | **第十轮两次实测均为 3/4 格**。两次 RSRP −90 dBm、RSSI −68 dBm，间隔 8.126 秒。界面两次回报已绘制，带叉表示未注册。该轮恢复后未启用日用测量 |
| 主动搜网 | 第八、九轮均返回 `70 InvalidOperation`。第九轮搜网前后都报告 LTE，仍在搜索，未注册。未取得网络列表 |
| 日用恢复 | 每轮都已回到 B 槽，校验原启动镜像范围和 initramfs。当轮恢复时 PCIe2 关闭，临时目录和模块已清除 |

上表的十轮无卡试验均使用临时内存启动。没有刷写分区、切槽、写回 EFS 或校准数据。前五轮共拒绝 47 次写请求。第六至十轮只允许两个临时对象在锁定内存中读写。第七至十轮每轮的 `server_check.txt` 和 `mcfg.tmp` 各完成一次写入，另有一次写入未完成。退出时均已检查两块缓冲区清零。尚未验证注册、移动数据、通话、短信、长期功耗或休眠恢复。

## 本地复核

在 Linux 上安装 Python 3.11 或更新版本、支持 GNU C11 的 `cc`、Linux 用户空间头文件（含 `linux/qrtr.h`）和 GNU patch。临时目录需可执行编译得到的测试程序。在仓库根目录运行以下命令，无需管理员权限、手机、网络、固件或预先构建的内核。

```sh
python3 -IB scripts/test-alioth-x55-source.py
```

该入口在干净目录中使用 Python 3.12 和 3.14 分别通过 **308 项测试**。加 `-v` 查看各项结果。仅核对十次临时启动记录可运行 `python3 -IB tests/test_alioth_cellular_radio_record.py -v`。它会对照试验程序和模块摘要、事务数量、空槽判据、文件请求计数和重启后的检查结果。

[日用驱动和服务](cellular/live)对应[两轮试跑和普通开机记录](tests/fixtures/k40-x55-live.json)。`python3 -IB tests/test_alioth_cellular_live_record.py -v` 核对服务版本、清理、开机时序、驱动收发计数和锁屏恢复读取。[日用界面回放](docs/X55_LIVE.zh-CN.md#独立复核界面)覆盖 36 项测试，包含前一版的 20 项。[连续采样联调](docs/X55_LIVE.zh-CN.md#离线复核)另用模拟时钟检查约 74 小时内的 52,000 条合成读数，真机续航和长时间收信仍待实测。

## 阅读源码

- [板级连接与枚举](cellular/pcie)和[临时镜像](cellular/boot)限定试验机型及模块加载条件。
- [原厂文件映射](docs/STOCK_MODEM.zh-CN.md)、[只读校验和临时存储](cellular/firmware)及[启动专用驱动](cellular/start)对应本机固件启动。
- [QMI 编解码](cellular/radio/QMI.zh-CN.md)、[逻辑卡与物理槽判据](cellular/radio/REASONS.zh-CN.md)、[原厂配置目录](cellular/radio/PR_FILES.zh-CN.md)及[只读文件服务](cellular/radio/PR_SERVICE.zh-CN.md)对应无卡试验。
- [双空槽版本](cellular/radio/build_tray.py)在[服务公告修订版](cellular/radio/build_iid3.py)上保留物理槽复核，将没有应用的逻辑 `no_atr` 视为与空槽相容。[脱敏记录](tests/fixtures)保留各轮的独立结果。

[流控对照](cellular/radio/RAM_SERVICE.zh-CN.md#第六轮后的流控对照)保留每 5 包请求确认和 10 包暂停的限制，增加对高通双控制端口格式的识别，分别统计 QRTR、MHI 和设备锁等待。

[临时低功耗时序](cellular/radio/QMI.zh-CN.md#临时低功耗与在线复核)在每个动作前重取连续两组空槽、模式和一次注册状态。共用同一套文件访问限制。[延时对照](cellular/radio/QMI.zh-CN.md#在线后的延时对照)只延长最后两组采样前的等待。[实测](docs/X55_RADIO.zh-CN.md#第九轮读到无卡信号)已取得 LTE 接收功率。

[原 `X55v1` 信号接口](docs/X55_STATUS.zh-CN.md)仅在试验启动中向本机发布有时限的无卡 LTE 接收功率。第十轮去掉主动搜网，保留 27 次请求上限。[桌面补丁](desktop-signal-v0712/0010-x55-status.patch)和[读数模块](desktop-signal-v0712/x55_status.dart)展示 Denial 0.7.12 上的界面接入。日用版增加 [`X55v2` 读取器](desktop-live-v0712/x55_live.dart)，沿用原信号格绘制。此处未附带完整桌面、认证组件或手机安装程序。

## 公开范围

这是蜂窝适配的源码快照。完整工作区的构建和 ARM64 虚拟机命令依赖指定版本的工具链、内核树、日用镜像、系统底包和原厂参考件。仓库中[十三组构建产物的摘要](metadata/alioth-candidates.sha256)用于核对已有产物。单独运行完整测试发现命令会选中依赖这些输入的项目，普通检出请使用上面的源码测试入口。

仓库不附带镜像、固件、内核模块二进制文件、设备专属数据、原始通信记录、登录信息或远程操作脚本。不要复用其他设备的 EFS、DDR 或射频校准数据。各源文件和上游补丁保留原有许可及署名。
