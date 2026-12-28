# Redmi K40 的 X55M 原厂文件与 Sahara ID 38

**2026-12-28 已用本机文件[完成一次受控启动](X55_START.zh-CN.md)。** 本机 `modem_b` 的 13 份公共文件共 88,645,703 字节，摘要与下文锁定的参考件一致，可用 `python3 -IB cellular/firmware/reference.py` [离线复核](../cellular/firmware/reference.py)。实际使用本机的 9 份公共文件及 4 份专属内存副本。此次没有收到 ID 38 请求。没有对全部 13 份文件逐一验证厂商签名，也不能从这批相同文件确定整机固件版本。

后续[无卡试验](X55_RADIO.zh-CN.md)还在手机端核对了 `image/modem_pr` 的 338 个原厂文件，合计 38,698,738 字节。只读服务没有收到读取请求，未向基带发送这些文件的内容。核验方法见[配置目录](../cellular/radio/PR_FILES.zh-CN.md)。

## 12 月 26 日的目录预检

**本机当前槽的 13 个外置 X55M 文件均有完整目录项和 FAT 簇链。** 2026-12-26 17:18 UTC 在 Linux 7.2.0 上用[只读解析器](../scripts/alioth_fat16.py)核对了目录布局。设备板型、槽 b、`modem_b` 标签、块设备号及内核报告的 469762048 字节容量必须一致。此次只读卷头、双份 FAT、根目录、`image` 与 `image/sdx55m` 三层目录。没有读取这些文件的内容，没有挂载、复制、写入或尝试启动基带。

[本机读回](../tests/fixtures/k40-modem-layout.json)包含 6、8、21、23、25、29、33、36、37、38、40、41、42 号。ID 38 在本机的名字也确实为 `xbl_cfg.elf`。同级 `modem_pr` 目录存在，未进入。预检不触碰 EFS、DDR 和校准文件。当前 power4 缺少启用的 PCIe2，基站、移动数据和真实定位仍未验收。

| 检查对象 | 本轮结果 |
|---|---|
| Denial 底包固件目录 | 13 个目标文件命中 0 个，没有 `modem_pr` 目录 |
| 已锁定的全球版 FAT16 参考件 | 12 个精确文件名，加上 ID 38 的一个别名后覆盖 13 个目标。包含 `image/modem_pr` 目录，未检查目录内容 |
| 国行 Redmi K40 | 13 个公开文件的目录项、长度非零与簇数均已核实。版本、签名与设备专属依赖未核实，不能据此启动 |

## 原厂来源和地区

- [LineageOS 的国行 K40 机型表](https://github.com/LineageOS/lineage_wiki/blob/f09fc3896481b5f9c2f468c6c374b502b2806691/_data/devices/alioth_variant2.yml#L5)列出 `OS1.0.3.0.TKHCNXM`。表内小米服务器 `bn.d.miui.com` 对应的 Recovery 名称为 `miui_ALIOTH_OS1.0.3.0.TKHCNXM_eab81b6bf0_13.0.zip`。[该机型解包说明](https://blob.lineageos.org/preview/wiki/519000/devices/alioth/fw_update/variant2/)给出从 OTA payload 得到的 `modem.img`。这里只参考名称和包结构，不采用其中的刷写步骤。
- [国行 HyperOS 社区索引](https://xmfirmwareupdater.com/hyperos/alioth/stable/OS1.0.10.0.TKHCNXM/)另列 `OS1.0.10.0.TKHCNXM`。同一型号存在多个版本。[Fastboot 历史目录](https://xiaomirom.com/en/rom/redmi-k40-poco-f3-alioth-china-fastboot-recovery-rom/)的 `alioth_images_*.tgz` 与 Recovery ZIP 是两种容器。未核验国行归档内是否采用 `images/NON-HLOS.bin`、是否与任何 `modem.img` 相同，不能凭文件名、更新日期或短校验串选择版本。
- [POCO F3 全球版机型表](https://github.com/LineageOS/lineage_wiki/blob/f09fc3896481b5f9c2f468c6c374b502b2806691/_data/devices/alioth_variant1.yml#L6)给出 `OS1.0.2.0.TKHMIXM`。对应的[完整 Recovery](https://xmfirmwareupdater.com/hyperos/alioth/stable/OS1.0.2.0.TKHMIXM/)与[社区整理的固件 ZIP](https://xmfirmwareupdater.com/firmware/alioth/stable/OS1.0.2.0.TKHMIXM/)大小和摘要不同。原离线指纹研究记录了后者的命名，且锁定了本地参考件的 SHA-256。历史 Android vendor 版本线索也带 `TKHMIXM`。这些证据不能确定手机实际 modem 版本或国行兼容性。没有校验原 ZIP 与小米直发包之间的字节关系。

## 文件映射改进

- 原 [guard4 的 Sahara 表](../cellular/kernel/alioth_sahara.c#L30-L48)请求 ID 38 的 `qcom/sdx55m/xbl_config.elf`。参考件 FAT 目录有 `image/sdx55m/xbl_cfg.elf`。[同机 Phonewave 实现](https://github.com/FFT-infra/phonewave/blob/abaee7fe7e077108bad2af2842ec31ea66b9db71/devices/alioth/boot/tail/alioth-modem/sahara_srv.py#L31-L37)也把 ID 38 对应到 `xbl_cfg.elf`。旧导入器会拒绝这个文件名。基带是否真的会请求此 ID 仍待实测。
- [导入器](../scripts/prepare-alioth-cellular-firmware.py#L27-L39)仅对这个确切的相对路径增加别名。清单保留原路径和原文件 SHA-256。通过校验后，目标文件为 `usr/lib/firmware/qcom/sdx55m/xbl_config.elf`，不改文件内容。旧路径照常支持，两个名称同时列入清单会因目标重名被拒绝。不得用独立的 AP 启动分区镜像替代这个基带内部文件。
- 仅面向原有的合法、版本匹配的已解包 OEM 目录和可信清单。未改变内核、模块、原白名单、现有构建锁或任何旧包。不为海外参考件生成导入清单。7.4 Fusion 的用户态可能直接使用原名，不能将 guard4 暂存目录直接用于它。

## 可重跑的离线预检

```sh
python3 -I -B scripts/check-alioth-stock-modem.py
python3 -I -B droidloom-mm-r2/preflight.py
python3 -I -B -m unittest discover -s tests -p 'test_alioth_stock_modem.py' -v
python3 -I -B -m unittest discover -s tests -p 'test_alioth_cellular.py' -v
python3 -I -B -m unittest discover -s tests -p 'test_alioth_mm_r2.py' -v
```

第一条命令只接受现有固定的 `build/alioth-reference/modem-stock-reference.img` 普通文件。无路径参数，拒绝链接、长度或摘要不匹配。验证整个参考件摘要后，[预检器](../scripts/check-alioth-stock-modem.py)检查 FAT16 双表、短名与长名校验、目录、白名单文件的非空长度与完整簇链。此件保留了较大的卷声明，文件恰好结束于最后一个已分配簇末尾，允许省略后面的空闲区域。仅检查指定文件的分配关系，未验证文件格式、签名或其余文件系统。不会挂载卷、打开设备、遍历运营商配置、解析专属数据、输出厂商文件内容或创建解包目录。

第二条命令核对的是原底包和 guard4 模块。两项检查的数据源不同。核心 ID 为 6 `apps.mbn`、8 `qdsp6sw.mbn` 和 21 `sbl1.mbn`。实际启动还受版本、板型、签名、设备专属 EFS 与 DDR、PCIe 和 MHI 状态约束。两份预检的 `authorized_to_start` 均固定为假。

[11 项测试](../tests/test_alioth_stock_modem.py)在临时匿名卷以及可用的固定参考件上验证完整卷、裁剪空闲尾部、损坏和重叠簇链、错误摘要、链接、长名、重复目标和两种 ID 38 名称。其中四项覆盖目录检查、非白名单文件、命令行限制和映射一致性。导入回放只用合成文件。撤回时恢复导入器原来的文件名判断即可，已生成的 guard4 和 Android 包无需回退。
