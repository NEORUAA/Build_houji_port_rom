# Xiaomi 14 · hongkong 系统移植

在 **Actions → Build ROM for Houji → Run workflow** 填写官方全量 OTA 的 HTTPS 直链，`VENDOR_URL` 对应 houji 底包，`URL` 对应 hongkong 移植源。构建通过后自动以预发布形式上传到 [Releases](https://github.com/NEORUAA/Build_houji_port_rom/releases)。下载同一版本的全部分卷，用 7-Zip 从 `.zip.001` 打开并解压。也可按发布说明合并分卷，校验完整 ZIP 后再解压。

| 输入 | 设备 | 取用内容 |
| --- | --- | --- |
| houji | Xiaomi 14 | 目标分区大小、product、扩展策略、启动链描述及原版镜像 |
| hongkong | 小米 18 Pro | system、system_ext、框架和 SystemUI |

保留 houji 的相机、指纹、机型标识。构建时从 hongkong 的 mi_ext 同步 HyperOS 版本号、名称、代号、Beta 和发布标记。底包版本可查 `ro.product.build.version.incremental`，框架版本可查 `ro.system.build.version.incremental`。

## 本地构建

准备 [KernelSU 官方 ksud](https://github.com/tiann/KernelSU/releases)（可用 KSUD 指定路径）、lz4、Python 3.11+、OpenSSL 3、curl、payload-dumper-go 2.1.0、带 LZ4 的 erofs-utils 1.9.4、[lptools](https://github.com/sekaiacg/lptools/releases/tag/lptools-260109)（lpmake、lpdump、lpunpack、simg2img）和 Android SDK Build Tools（aapt2、apksigner 和 Java）。将工具加入 PATH，或用 ANDROID_HOME 指定 SDK。按底包、移植包的顺序指定 ZIP，文件名可以自定义。

```sh
python3 build.py /path/to/houji.zip /path/to/hongkong.zip
```

目录内各有一份以 houji-ota_full- 和 hongkong-ota_full- 开头的 ZIP 时，也可运行 `python3 build.py /path/to/otas`。每次构建独立解包，校验小米签名和 payload 分区摘要。官方换证时需核验新证书。

当前适配相同 Android SDK 的全量 A/B 包。移植源安全补丁和 vbmeta_system 回滚索引须至少与底包相同。脚本会检查 SELinux 映射、EROFS 布局和分区容量。跨代系统或分区结构变化可能需要重新适配。

## 一体包

构建输出 `out/houji-super-fastboot-<底包版本>_hongkong-<移植源版本>.zip`，解压后使用 fastboot 刷入。应用和功能随系统加载，无需安装模块或运行应用安装脚本。

| 文件 | 内容 |
| --- | --- |
| super.img、super_ext.img | 同一套动态分区的两张 Android sparse 镜像，必须配套使用 |
| vbmeta.img、vbmeta_system.img | 本次构建配套的 AVB 校验信息 |
| build.json | 两包来源、分区字节数、应用清单、功能配置与回滚索引 |
| firmware-update/ | 底包 OTA 提供的非动态固件及 KernelSU 修补版 init_boot |
| flash_keep_data.bat、flash_keep_data.sh、flash.py | Windows、macOS、Linux 保数据线刷入口 |
| SHA256SUMS | 镜像、脚本与构建清单的 SHA-256 |

从 houji 底包 payload 的动态分区元数据读取 super、super_ext 容量和分区组上限。构建按每个镜像加上 AVB 后的大小分配逻辑分区，超过分区组上限时停止。打包后解开 sparse 镜像，读取两份槽位元数据并逐个提取 A 槽分区校验 SHA-256。

- system 和 system_ext 来自 hongkong，扩展 SELinux 策略沿用 houji。
- product 基于 houji 重建。按两份 OTA 的包名、路径、签名、versionCode 和依赖筛选单 APK，直接替换预装文件并移除对应的旧 oat 目录。设备上已有的应用更新可能优先加载。
- mi_ext 写入版本信息、软件功能配置和匹配的 WPS 插件。AI 高清图标沿用底包的图标模型。保留原机相机、息屏、壁纸、桌面以及硬件加速配置。
- odm、vendor、vendor_dlkm、system_dlkm、mi_product 直接取自 houji。

重建的分区使用 SHA-256 哈希树，省略 FEC。本地签名密钥存放在 `work/port-<位数>.pem`，临时 Actions runner 每次生成新密钥。

## 保数据线刷

当前为小米 14 实验性移植，尚待 houji 真机启动和解密验证。

适用于 Bootloader 已解锁的 Xiaomi 14（houji）。先备份重要数据，核对 Release 的分卷及整包校验值，完整解压到电脑。安装 Python 3.11+ 和 Android Platform Tools，将 fastboot 加入 PATH。手机进入 Bootloader Fastboot 模式。

Windows 双击 `flash_keep_data.bat`，macOS 和 Linux 在解压目录运行 `sh flash_keep_data.sh`。也可以直接使用 Python。

```sh
python3 flash.py --verify-only
python3 flash.py --check --mode update
python3 flash.py --mode update
```

第一条只校验包，第二条连接设备预检，第三条列出写入计划，输入 `FLASH` 后开始。多设备时加 `--serial SERIAL`。需要停留在 fastboot 时加 `--no-reboot`。

| 模式 | 写入范围 |
| --- | --- |
| update | 同槽默认模式，只更新 super、super_ext 和配套的两张 vbmeta，保留现有固件和 KernelSU |
| ksu | 更新系统及目标槽固件，使用本次底包修补的 KernelSU LKM 镜像 |
| stock | 更新系统及目标槽固件，使用原厂 init_boot，原有 Root 会失效 |
| keep | 同槽更新系统及固件，跳过 init_boot，适用于现有补丁与目标内核兼容的设备 |

构建从签名 OTA 获取物理分区清单，从 boot 内核识别 KMI，使用 ksud 修补同一底包的 init_boot。新增未知分区或无法识别内核时会停止构建，待核对兼容性。包内两张 vbmeta 来自本次移植签名。官方线刷包独有的分区镜像不会从其他版本补入。

线刷只读取机型和当前槽位，不比较手机现有版本。当前包从 A 槽启动。从 B 槽刷入时选择 ksu 或 stock，脚本写入目标槽并在成功后切槽。重写共享 super 和 super_ext 会覆盖原 B 槽逻辑分区。脚本保留 userdata 和 metadata。跨版本刷写前请自行确认固件和防回滚兼容性。写入失败时保持 fastboot 连接，排除错误后重试。

旧版线刷包可在仓库目录运行新版脚本，保留解压目录中的原始文件以供校验。

```sh
python3 flash.py --package-dir /path/to/extracted-rom --mode update
```

## 保数据回官方

保留实际使用的移植 ZIP，收到更新的 houji 官方全量包后执行只读检查。

```sh
python3 check_return.py /path/to/installed-port.zip /path/to/new-houji.zip
```

检查以该移植包的 build.json 为准，核对机型、清除数据与降级标记、SDK、补丁日期、构建时间、整包签名、boot、vbmeta 和 vbmeta_system 回滚索引及 init_boot 是否存在。

当前产物为实验性分区镜像，无法通过系统更新器直接安装。锁屏解密、应用数据迁移和回官方兼容性需按具体版本验证。回官方全量包时需要为目标版本重新适配 KernelSU。

参考 [bixi 构建项目](https://github.com/NEORUAA/Build_bixi_port_rom)、[Build_houji_port_rom](https://github.com/YuKongA/Build_houji_port_rom)、[Action_Build_ROM](https://github.com/Kyuofox/Action_Build_ROM)、[Android 版本绑定](https://source.android.com/docs/security/features/keystore/version-binding) 和 [OTA 全量升级](https://source.android.com/docs/core/ota/tools)。
