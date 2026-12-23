# 开发交接说明（换电脑继续开发）

本目录是飞牛 fnOS FPK 应用的完整源码工程，换机后按本文即可复现开发与打包环境。

## 1. 目录结构

```
BluRayRemuxKit-fnos/
├── manifest                  # 应用元信息（appname/version/display_name/依赖 python312 等）
├── ICON.PNG                  # 包图标 64×64
├── ICON_256.PNG              # 包图标 256×256
├── config/
│   ├── privilege             # 运行用户/组 blurayremuxkit
│   └── resource              # 共享目录声明
├── cmd/                      # 生命周期脚本：main(start/stop/status)、install/upgrade/config/uninstall 回调
├── app/
│   ├── server.py             # HTTP 服务（Unix Socket + 本地 TCP 调试），REST API 与静态页
│   ├── core/
│   │   ├── tools.py          # 配置、日志、外部工具探测、路径授权
│   │   ├── scanner.py        # BDMV/ISO 扫描、光盘名解析
│   │   ├── remux.py          # 轨道筛选、输出规划、mkvmerge 命令行
│   │   └── jobs.py           # 任务队列、并发、取消、重试、空间预检
│   ├── ui/
│   │   ├── config            # 桌面入口（type=iframe，网关 /app/BluRayRemuxKit）
│   │   └── images/           # 入口图标 icon_64.png / icon_256.png
│   └── www/index.html        # 单页中文界面（扫描转换/任务队列/设置/依赖与说明）
├── wizard/README
├── tools/build_fpk.py        # 构建脚本（打包 + 修权限 + 校验）
└── README.md                 # 功能、输出规则、安装依赖、升级须知
```

## 2. 环境准备

1. Python 3.9+（仅用于本地调试与构建脚本，应用运行依赖飞牛系统应用 python312）。
2. `pip install pillow`（只在需要重新生成图标时用到）。
3. fnpack 1.3.4（Windows 版为单文件可执行，无扩展名）。放到任意目录后设置环境变量 `FNPACK` 指向它，或每次用 `--fnpack` 传路径。
4. 可选：Git。本工程当前没有 `.git`，如需版本管理先 `git init` 再提交。

## 3. 本地调试运行

Unix Socket 模式只在 Linux 生效，Windows/macOS 用 TCP 模式：

```powershell
$env:WWW_DIR="<工程>\app\www"
$env:BRS_HTTP_PORT="8899"
$env:BRS_DATA_DIR="<临时目录>\data"
$env:BRS_CONF_DIR="<临时目录>\conf"
$env:TRIM_DATA_SHARE_PATHS="<允许浏览的目录>"   # 目录选择器的可浏览根
python <工程>\app\server.py
# 浏览器打开 http://127.0.0.1:8899
```

Linux/macOS 同理用 `export`。`GATEWAY_PREFIX` 用于模拟网关前缀，留空即可。

## 4. 构建 FPK

```bash
python tools/build_fpk.py --fnpack /path/to/fnpack              # 本地调试包（--nosign）
python tools/build_fpk.py --fnpack /path/to/fnpack --signed \
       --key developer.key --cert developer.crt                # 正式签名包
```

产物在工程根目录 `BluRayRemuxKit.fpk`。脚本会自动完成两件手工操作容易漏掉的事：

- Windows 上 fnpack 打出的 `cmd/*` 权限是 0666，飞牛执行启动脚本会失败 → 统一改为 0755；
- 本地跑过服务后 `app/core/__pycache__` 会被打进 `app.tgz` → 构建时自动剔除。

## 5. 必须记住的几个约束

| 约束 | 说明 |
|---|---|
| 入口类型 | `app/ui/config` 中 `type: iframe`：点桌面图标在飞牛页面内弹窗打开，不跳浏览器；改 `url` 类型会变成新标签页。 |
| 入口标识 | `manifest` 的 `desktop_applaunchname` 必须与 `app/ui/config` 里的 key（`BluRayRemuxKit.Application`）一致，否则桌面无图标。 |
| 图标尺寸 | `ICON.PNG` 必须 64×64，`ICON_256.PNG` 256×256；入口图标用 `icon_{0}.png` 占位符自动选 64/256。 |
| 更新入口需重装 | 飞牛在安装时把入口与图标写进应用数据库，替换 FPK 后要**先卸载旧版再安装**，否则桌面上仍是旧入口。 |
| 目录授权 | 目录选择器只能浏览 `TRIM_DATA_ACCESSIBLE_PATHS`、`TRIM_DATA_SHARE_PATHS` 与配置 `scan_paths`；空授权时回退 `/vol1..4`、`/mnt`、`/media`。 |
| 外部工具 | 转换依赖 `mkvmerge`（mkvtoolnix）、ISO 依赖 `7z`（p7zip-full）；真机需 `sudo apt install -y mkvtoolnix p7zip-full`。 |
| 输出规则 | 单视频 `<输出根>/<光盘名>/<光盘名>.mkv`；多视频且 `per_video_folder=true` 时每个视频独立子目录。 |
| 前端 id | 目录选择统一走 `pickDir(targetId)` + `#dlgBrowse`，新增选择入口复用同一弹窗，不要另写一套。 |

## 6. 待办（换机后可继续）

- 正式签名发布：`fnpack build --key key.pem --cert cert.pem`，并在飞牛应用中心验证签名包安装。
- 真机验收：在飞牛设备装 `mkvtoolnix`、`p7zip-full`，用真实 BDMV / ISO 跑通一次完整转换与空间预检。
- `/api/browse` 对不存在或未授权路径目前偶发返回 500，建议改为 400/404 并给可读提示。
- 功能扩展点见 `BluRayRemuxKit技术解析报告.md`（原 GitHub 项目解析，含 E1–E13 扩展建议）。
- 可选：接入 Git（`git init` + 远端），便于后续提交与协作。

## 7. 版本记录

| 日期 | 变更 |
|---|---|
| 2026-12-23 | 自定义目录与输出根目录改为「只读输入框 + 选择…按钮」；按钮与输入框中线对齐；入口补 `feature.app`；`ICON.PNG` 修正为 64×64；新增 `tools/build_fpk.py`；README 增补升级须知 |
