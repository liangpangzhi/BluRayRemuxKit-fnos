# 蓝光原盘无损转换（BluRayRemuxKit for fnOS）

把蓝光原盘（BDMV 文件夹 / ISO 镜像）扫描出来，用 mkvmerge 无损直通封装成 MKV，成品直接写回镜像所在的文件夹、与镜像同名。

## 声明

- 本仓库是 **飞牛 fnOS（flynas）第三方 FPK 应用的非官方移植与增强版**，与上游项目作者无关，也不代表其官方发布。
- 上游项目：<https://github.com/chen8945/BluRayRemuxKit>，原始思路、算法与部分实现归原作者所有，版权归其所有。
- 本仓库仅做飞牛平台化移植与本地化增强（Web 界面、任务队列、目录选择、内置依赖等），遵循上游项目的许可条件使用；如原作有异议请联系本仓库作者处理。
- 内置的第三方二进制：MKVToolNix（mkvmerge 74.0.0，GPL）、7-Zip（7zz 26.06，LGPL + unRAR 限制），版权归各自作者，仅随安装包分发以便离线使用。

## 关键信息

- 应用名：`BluRayRemuxKit`，版本 `1.1.0`
- 桌面入口：`BluRayRemuxKit.Application`，`type=iframe`，在飞牛桌面窗口内嵌打开，不跳转浏览器新页面
- 网关前缀：`/app/BluRayRemuxKit`
- 应用图标：`ICON.PNG` 64×64、`ICON_256.PNG` 256×256
- 运行时依赖：仅飞牛系统应用 `python312`；转换工具与运行库全部随包内置
- 运行身份：`root`（加入 `disk` 组），以便完整浏览目录树、读写任意存储卷

## 功能

| 能力 | 说明 |
| --- | --- |
| 扫描原盘 | 递归扫描多个指定目录，识别 `BDMV` 原盘文件夹与 `.iso` 镜像，最多 400 个 |
| 光盘名称解析 | 优先读取 `BDMV/META/DL/bdmt_*.xml` 的 `di:name`，ISO 优先读内部 `bdmt`，取不到用文件夹名 / 文件名 |
| 正片识别 | 「只转换时长最长的正片」或「达到最短时长阈值的全部视频」两种策略 |
| 无损封装 | `mkvmerge` 直通封装，视频从不重编码，只决定封装哪些音频 / 字幕轨 |
| 轨道处理 | 丢弃评论音轨、每种语言只保留最高规格音轨、字幕可选仅保留中英文 |
| 任务队列 | 并发数设置、进度百分比、取消、重试、移除、任务日志、记录持久化 |
| 空间预检 | 转换前按源体积 ×1.05 校验目标目录剩余空间，不足直接失败并提示 |
| 同名保护 | 目标文件已存在时自动追加 ` (2)`、` (3)`，不覆盖 |

## 输出规则

- 输出目录固定为**源镜像 / 原盘所在文件夹**，不再单独配置输出根目录。
- 文件名取镜像文件名（去掉扩展名）：`电影.iso` → `电影.mkv`；BDMV 文件夹取文件夹名。
- 一碟多正片（关闭「只转换最长正片」时）：`<镜像目录>/<镜像名> - 01.mkv`、`<镜像名> - 02.mkv`。
- 同名已存在时追加 ` (2)` 等序号；名称中的非法字符替换为空格并做长度截断。

## 依赖（全部内置，无外部依赖）

| 依赖 | 随包位置 | 版本 |
| --- | --- | --- |
| mkvmerge | `app/bin/mkvmerge`（安装后 `应用目录/bin/mkvmerge`） | MKVToolNix 74.0.0 |
| 7-Zip | `app/bin/7z`（官方自包含 `7zz`） | 26.06 |
| 运行库 | `app/lib/`（22 个 `.so`，含 libmatroska、libebml、Qt5、FLAC 等） | — |

- 启动脚本 `cmd/main` 与所有子进程都会注入 `LD_LIBRARY_PATH=应用目录/lib`、`PATH=应用目录/bin:...`，因此离线安装后开箱即用，**不需要** `apt install mkvtoolnix p7zip-full`。
- 源码仓库不包含二进制（体积较大）：从本仓库 **Releases** 下载 `.fpk` 即可得到含内置依赖的完整包；自行构建时，把与设备架构一致的 `mkvmerge`、`7z` 放入 `app/bin/`，把依赖库放入 `app/lib/` 后再打包。
- 应用「依赖与说明」页会显示 `mkvmerge 内置 v74.0.0`、`7zz 内置 v26.06` 与各自路径。

## 安装与升级

1. 从 Releases 下载 `BluRayRemuxKit-1.1.0-bundled-deps.fpk`。
2. 飞牛「应用中心 → 手动安装」选择该 FPK，安装后桌面出现「蓝光原盘无损转换」图标。
3. **升级必须先卸载旧版再安装**：飞牛在安装时把桌面入口和图标写进应用数据库，直接覆盖会出现旧入口（可能跳浏览器）与占位图标。卸载不删除数据目录 `/vol1/@appdata/BluRayRemuxKit`，配置与任务记录会保留。

## 使用流程

1. 打开应用，进入「扫描转换」页，点「选择文件夹」逐个添加要扫描的目录（可加多个，胶囊清单可单独移除）。
2. 设置扫描深度，点「开始扫描」，勾选要转换的光盘，点「提交到队列」。
3. 「任务队列」页查看进度与日志；完成后成品出现在源 ISO / 原盘所在文件夹，与镜像同名。
4. 「设置」页可调正片识别策略、轨道处理、并发数、是否删除源文件等；外部工具路径留空即使用内置版本。

## 目录结构

```
BluRayRemuxKit-fnos/
├── manifest                  # 应用元信息（appname/version/display_name/依赖 python312）
├── ICON.PNG / ICON_256.PNG   # 包图标 64×64 / 256×256
├── config/
│   ├── privilege             # 运行身份（root + disk 组）
│   └── resource              # 共享目录声明
├── cmd/                      # 生命周期脚本：main(start/stop/status) 与各回调
├── app/
│   ├── server.py             # HTTP 服务（Unix Socket），REST API 与静态页
│   ├── core/
│   │   ├── tools.py          # 配置、日志、内置工具探测（bin/lib 注入）
│   │   ├── scanner.py        # BDMV/ISO 扫描、光盘名解析
│   │   ├── remux.py          # 轨道筛选、mkvmerge 命令行、进度解析
│   │   └── jobs.py           # 任务队列、并发、取消、重试、空间预检、输出落点
│   ├── ui/                   # 桌面入口与入口图标
│   ├── www/index.html        # 单页中文界面
│   ├── bin/                  # 内置 mkvmerge、7z（仓库不含，随 FPK 分发）
│   └── lib/                  # 内置运行库（仓库不含，随 FPK 分发）
├── tools/build_fpk.py        # 构建脚本（打包 + 修权限 + 校验）
├── README.md
└── DEV-GUIDE.md              # 开发交接说明
```

## 配置项（config.json）

| 键 | 默认 | 说明 |
| --- | --- | --- |
| scan_paths | [] | 扫描目录清单 |
| scan_depth | 4 | 扫描深度 |
| keep_largest_only | true | 每张盘只转换最长正片 |
| min_duration_minutes | 20 | 最短视频时长阈值 |
| commentary | drop | drop 丢弃评论音轨，keep 保留 |
| best_audio | true | 每种语言仅保留最高规格音轨 |
| simplify_subs | false | 字幕仅保留中英文 |
| delete_source | false | 转换成功后删除源镜像（高风险） |
| max_concurrent | 1 | 并发任务数 |
| mkvmerge_path / sevenzip_path | 空 | 外部工具绝对路径，空则用内置版本 |
| extra_args | 空 | 追加给 mkvmerge 的额外参数 |

> 1.1.0 起已移除 `output_dir`、`per_video_folder`：输出固定写回镜像所在文件夹、与镜像同名。

## 打包

```bash
python tools/build_fpk.py --fnpack /path/to/fnpack                        # 本地调试包（--nosign）
python tools/build_fpk.py --fnpack /path/to/fnpack --signed \
       --key developer.key --cert developer.crt                           # 正式签名包
```

脚本会自动把 `cmd/*` 权限改为 0755，并剔除 `__pycache__`。产物为工程根目录 `BluRayRemuxKit.fpk`。

## 已知限制

- 视频轨只做直通，不做转码；播放端需支持对应编码（H.264 / HEVC / VC-1）。
- ISO 需用内置 7z 把主视频流解到应用临时目录，转换期间临时占用与主视频流体积相当；任务结束后自动清理。
- 一张盘若为多段播放列表，当前只封装识别出的正片流，未做多段无缝拼接。
- 蓝光菜单、章节缩略、多角度信息不保留。
- 需要 `os_min_version >= 1.1.3100` 的飞牛系统。

## 版本记录

| 日期 | 版本 | 变更 |
| --- | --- | --- |
| 2026-12-23 | 1.0.0 | 首个可安装版本：扫描、队列、无损封装、目录选择 |
| 2026-12-23 | 1.0.1 | 修复网关 502（socket 移至安装目录 `app.sock`） |
| 2026-12-23 | 1.0.2 | 扫描目录选择按 sacd2dsf 重做：多目录胶囊清单、目录弹窗可上钻、错误内联提示；改为 root 运行 |
| 2026-12-24 | 1.1.0 | 成品写入镜像所在文件夹并与镜像同名；内置 mkvmerge 与 7-Zip 及全部运行库，安装后无外部依赖 |
