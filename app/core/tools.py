#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基础工具层：配置读写、外部命令探测与执行、日志。

仅使用 Python 标准库，保证在飞牛 fnOS 的 python312 运行时下零第三方依赖。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------- 路径与配置

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLE_BIN = os.path.join(APP_DIR, "bin")
BUNDLE_LIB = os.path.join(APP_DIR, "lib")

DATA_DIR = os.environ.get("BRS_DATA_DIR", "/tmp/brs-data")
CONF_DIR = os.environ.get("BRS_CONF_DIR", "/tmp/brs-conf")
LOG_DIR = os.environ.get("BRS_LOG_DIR", os.path.join(DATA_DIR, "logs"))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
CONFIG_FILE = os.path.join(CONF_DIR, "config.json")

DEFAULT_CONFIG: Dict[str, Any] = {
    "output_dir": "",
    "scan_paths": [],
    "scan_depth": 4,
    "keep_largest_only": True,
    "min_duration_minutes": 20,
    "commentary": "drop",
    "best_audio": True,
    "simplify_subs": False,
    "delete_source": False,
    "mkvmerge_path": "",
    "sevenzip_path": "",
    "extra_args": "",
    "max_concurrent": 1,
    "per_video_folder": True,
}

_config_lock = threading.Lock()


def ensure_dirs() -> None:
    for d in (DATA_DIR, CONF_DIR, LOG_DIR, JOBS_DIR):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError:
            pass


def load_config() -> Dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            cfg.update(saved)
    except (OSError, ValueError):
        pass
    cfg["_authorized_paths"] = split_paths(os.environ.get("TRIM_DATA_ACCESSIBLE_PATHS", ""))
    cfg["_share_paths"] = split_paths(os.environ.get("TRIM_DATA_SHARE_PATHS", ""))
    if not cfg.get("output_dir"):
        share = cfg["_share_paths"]
        cfg["output_dir"] = os.path.join(share[0], "output") if share else os.path.join(DATA_DIR, "output")
    return cfg


def save_config(patch: Dict[str, Any]) -> Dict[str, Any]:
    with _config_lock:
        cfg = dict(DEFAULT_CONFIG)
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                cfg.update(saved)
        except (OSError, ValueError):
            pass
        for key in list(DEFAULT_CONFIG.keys()):
            if key in patch:
                cfg[key] = patch[key]
        os.makedirs(CONF_DIR, exist_ok=True)
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_FILE)
    return load_config()


def split_paths(raw: str) -> List[str]:
    if not raw:
        return []
    raw = raw.strip()
    if os.path.isdir(raw):
        return [raw]
    return [p for p in raw.split(os.pathsep) if p and os.path.isdir(p)]


# ---------------------------------------------------------------- 日志

_log_lock = threading.Lock()


def log(message: str, name: str = "app.log") -> None:
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        line = "%s - %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
        with _log_lock:
            with open(os.path.join(LOG_DIR, name), "a", encoding="utf-8") as f:
                f.write(line)
    except OSError:
        pass


def tail_log(path: str, lines: int = 200) -> List[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = f.readlines()
        return [x.rstrip("\n") for x in data[-lines:]]
    except OSError:
        return []


# ---------------------------------------------------------------- 外部命令


def _candidate_bins() -> List[str]:
    return [
        BUNDLE_BIN,
        "/usr/local/bin",
        "/usr/bin",
        "/bin",
        "/var/apps/mkvtoolnix/target/bin",
    ]


def tool_env(base: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """执行内置工具时使用的环境：指向安装包自带的动态库与二进制目录。"""
    env = dict(base if base is not None else os.environ)
    if os.path.isdir(BUNDLE_LIB):
        old = env.get("LD_LIBRARY_PATH", "")
        env["LD_LIBRARY_PATH"] = BUNDLE_LIB + ((":" + old) if old else "")
    if os.path.isdir(BUNDLE_BIN):
        old_path = env.get("PATH", "")
        env["PATH"] = BUNDLE_BIN + ((":" + old_path) if old_path else "")
    return env


def is_bundled(path: Optional[str]) -> bool:
    """判断工具是否来自安装包内置，而非系统安装。"""
    if not path:
        return False
    try:
        return os.path.dirname(os.path.abspath(path)) == os.path.abspath(BUNDLE_BIN)
    except OSError:
        return False


def find_tool(name: str, configured: str = "") -> Optional[str]:
    if configured and os.path.isfile(configured) and os.access(configured, os.X_OK):
        return configured
    # 优先使用安装包内置的二进制：安装完成即自带 mkvmerge / 7z，无需系统预装
    for d in _candidate_bins():
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    found = shutil.which(name)
    if found:
        return found
    return None


def tool_version(path: Optional[str], args: Optional[List[str]] = None) -> str:
    if not path:
        return ""
    try:
        proc = subprocess.run(
            [path] + (args or ["--version"]),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=20,
            check=False,
            env=tool_env(),
        )
        lines = proc.stdout.decode("utf-8", "replace").strip().splitlines()
        return lines[0][:160] if lines else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def probe_tools(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = cfg or load_config()
    mkvmerge = find_tool("mkvmerge", cfg.get("mkvmerge_path", ""))
    sevenzip = (
        find_tool("7z", cfg.get("sevenzip_path", ""))
        or find_tool("7za", cfg.get("sevenzip_path", ""))
        or find_tool("7zz", cfg.get("sevenzip_path", ""))
    )
    makemkv = find_tool("makemkvcon", cfg.get("makemkvcon_path", ""))
    return {
        "mkvmerge": {
            "path": mkvmerge or "",
            "version": tool_version(mkvmerge),
            "bundled": is_bundled(mkvmerge),
        },
        "sevenzip": {
            "path": sevenzip or "",
            "version": tool_version(sevenzip, ["i"])[:120],
            "bundled": is_bundled(sevenzip),
        },
        "makemkvcon": {
            "path": makemkv or "",
            "version": tool_version(makemkv),
            "bundled": is_bundled(makemkv),
        },
    }


class ToolError(Exception):
    pass


def run_capture(cmd: List[str], timeout: int = 600) -> str:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            check=False,
            env=tool_env(),
        )
    except FileNotFoundError:
        raise ToolError("命令不存在: %s" % cmd[0])
    except subprocess.SubprocessError as exc:
        raise ToolError("命令执行失败: %s (%s)" % (cmd[0], exc))
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()[:800]
        raise ToolError("命令返回 %s: %s" % (proc.returncode, err or cmd[0]))
    return proc.stdout.decode("utf-8", "replace")


def human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024.0:
            return "%.2f %s" % (num, unit)
        num /= 1024.0
    return "%.2f PB" % num