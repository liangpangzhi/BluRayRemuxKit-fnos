#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BluRayRemuxKit for fnOS —— 应用服务端。

通过 Unix Socket 与飞牛统一网关对接（/app/BluRayRemuxKit），
也可通过环境变量 BRS_HTTP_PORT 以 TCP 方式启动，便于本地调试。
仅依赖 Python 标准库。
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import socketserver
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

from core import jobs as jobs_mod  # noqa: E402
from core import scanner, tools  # noqa: E402

APP_NAME = "BluRayRemuxKit"
APP_DISPLAY = "蓝光原盘无损转换"
APP_VERSION = os.environ.get("TRIM_APPVER", "1.0.0")
WWW_DIR = os.environ.get("WWW_DIR", os.path.join(APP_DIR, "www"))
PREFIX = (os.environ.get("GATEWAY_PREFIX", "") or "").rstrip("/")
SOCKET_PATH = os.environ.get("SOCKET_PATH", "")
HTTP_PORT = os.environ.get("BRS_HTTP_PORT", "")
HTTP_HOST = os.environ.get("BRS_HTTP_HOST", "127.0.0.1")

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

CONFIG_WRITABLE = set(tools.DEFAULT_CONFIG.keys())

manager: jobs_mod.JobManager = None  # type: ignore


# ---------------------------------------------------------------- 辅助


def allowed_roots() -> list:
    cfg = tools.load_config()
    granted = [p for p in (cfg.get("_authorized_paths") or []) if os.path.isdir(p)]
    roots = []
    roots.extend(granted)
    roots.extend(cfg.get("_share_paths") or [])
    if not granted:
        # 尚未在应用设置中授权目录时，退回到 NAS 常见卷，保证开箱可用
        for base in ("/vol1", "/vol2", "/vol3", "/vol4", "/mnt", "/media"):
            if os.path.isdir(base):
                roots.append(base)
    for extra in cfg.get("scan_paths") or []:
        if isinstance(extra, str) and os.path.isdir(extra):
            roots.append(extra)
    out = []
    for r in roots:
        r = os.path.realpath(r)
        if r not in out:
            out.append(r)
    return out


def is_allowed(path: str) -> bool:
    target = os.path.realpath(path)
    roots = allowed_roots()
    if not roots:
        return False
    for r in roots:
        if target == r or target.startswith(r.rstrip(os.sep) + os.sep):
            return True
    return False


def public_config() -> dict:
    cfg = tools.load_config()
    return {
        key: cfg.get(key)
        for key in CONFIG_WRITABLE
    }


def overview() -> dict:
    cfg = tools.load_config()
    tools_info = tools.probe_tools(cfg)
    out_dir = cfg.get("output_dir") or ""
    disk = {"total": 0, "free": 0, "path": out_dir}
    probe = out_dir
    while probe and not os.path.isdir(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    try:
        usage = shutil.disk_usage(probe or "/")
        disk = {"total": usage.total, "free": usage.free, "path": out_dir}
    except OSError:
        pass
    all_jobs = manager.list() if manager else []
    stats = {"queued": 0, "running": 0, "done": 0, "failed": 0, "canceled": 0}
    for job in all_jobs:
        stats[job.get("status", "queued")] = stats.get(job.get("status", "queued"), 0) + 1
    return {
        "app": {
            "name": APP_DISPLAY,
            "appname": APP_NAME,
            "version": APP_VERSION,
            "prefix": PREFIX,
        },
        "tools": tools_info,
        "config": public_config(),
        "paths": {
            "output_dir": out_dir,
            "authorized": cfg.get("_authorized_paths") or [],
            "shares": cfg.get("_share_paths") or [],
            "allowed_roots": allowed_roots(),
        },
        "disk": disk,
        "stats": stats,
    }


FILE_LIST_LIMIT = 200


def list_dir(path: str) -> dict:
    """列出目录下的子目录与文件，供界面目录选择器使用（交互参考 sacd2dsf）。"""
    roots = allowed_roots()
    base = os.path.realpath(path) if path else ""
    if not base or not os.path.isdir(base):
        base = os.path.realpath(roots[0]) if roots else "/"
    if not os.path.isdir(base):
        raise ValueError("目录不存在：%s" % base)
    # 浏览只做目录名/文件名的只读列举，不读取任何文件内容，因此不限制在授权根内；
    # 真正的授权校验在 /api/scan 与转换环节执行。
    dirs = []
    files = []
    iso_count = 0
    truncated = False
    error = ""
    try:
        iterator = os.scandir(base)
    except PermissionError:
        iterator = None
        error = "该目录无访问权限（应用账号无读权限）。请选择其他目录，或先在飞牛中为该应用授权此文件夹。"
    except OSError as exc:
        iterator = None
        error = "该目录暂时无法打开：%s" % exc
    for entry in (iterator or []):
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_dir(follow_symlinks=True):
                dirs.append({"name": entry.name, "path": entry.path})
                continue
            is_iso = entry.name.lower().endswith(".iso")
            if is_iso:
                iso_count += 1
            if len(files) >= FILE_LIST_LIMIT:
                truncated = True
                continue
            files.append({"name": entry.name, "path": entry.path, "iso": is_iso})
        except OSError:
            continue
    if iterator is not None:
        try:
            iterator.close()
        except Exception:
            pass
    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())
    parent = os.path.dirname(base)
    if parent == base or not os.access(parent, os.R_OK | os.X_OK):
        parent = ""
    quick = []
    for r in roots:
        r = os.path.realpath(r)
        if r not in quick:
            quick.append(r)
    return {
        "path": base,
        "parent": parent,
        "dirs": dirs,
        "files": files,
        "iso_count": iso_count,
        "truncated": truncated,
        "writable": os.access(base, os.W_OK),
        "authorized": is_allowed(base),
        "error": error,
        "quick": quick[:8],
    }


# ---------------------------------------------------------------- HTTP


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "BluRayRemuxKit/1.0"

    # ---- 响应工具
    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload: dict, status: int = 200) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"), MIME[".json"])

    def _ok(self, data=None) -> None:
        self._json({"ok": True, "data": data})

    def _err(self, message: str, status: int = 400) -> None:
        self._json({"ok": False, "error": message}, status)

    def _strip_prefix(self, path: str) -> str:
        if PREFIX and path.startswith(PREFIX):
            path = path[len(PREFIX):]
        return path or "/"

    def _read_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def log_message(self, fmt: str, *args) -> None:  # 降噪
        return

    # ---- 路由
    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = self._strip_prefix(parsed.path)
            query = parse_qs(parsed.query)
            if path.startswith("/api/"):
                return self._api_get(path, query)
            return self._static(path)
        except Exception:
            tools.log("GET %s 失败: %s" % (self.path, traceback.format_exc()))
            self._err("服务内部错误", 500)

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
            path = self._strip_prefix(parsed.path)
            body = self._read_body()
            if path.startswith("/api/"):
                return self._api_post(path, body)
            self._err("接口不存在", 404)
        except PermissionError as exc:
            self._err(str(exc), 403)
        except ValueError as exc:
            self._err(str(exc), 400)
        except Exception:
            tools.log("POST %s 失败: %s" % (self.path, traceback.format_exc()))
            self._err("服务内部错误", 500)

    # ---- API
    def _api_get(self, path: str, query: dict) -> None:
        if path == "/api/health":
            return self._ok({"status": "ok"})
        if path == "/api/overview":
            return self._ok(overview())
        if path == "/api/config":
            return self._ok(public_config())
        if path == "/api/jobs":
            return self._ok(manager.list())
        if path == "/api/browse":
            target = unquote((query.get("path") or [""])[0])
            try:
                return self._ok(list_dir(target))
            except PermissionError as exc:
                return self._err(str(exc), 403)
            except ValueError as exc:
                return self._err(str(exc), 404)
            except OSError as exc:
                return self._err("读取目录失败：%s" % exc, 500)
        if path.startswith("/api/jobs/") and path.endswith("/log"):
            job_id = path[len("/api/jobs/"):-len("/log")].strip("/")
            lines = int((query.get("lines") or ["200"])[0] or 200)
            return self._ok({"id": job_id, "lines": manager.log_tail(job_id, max(20, min(lines, 1000)))})
        self._err("接口不存在", 404)

    def _api_post(self, path: str, body: dict) -> None:
        if path == "/api/config":
            patch = {k: v for k, v in body.items() if k in CONFIG_WRITABLE}
            cfg = tools.save_config(patch)
            tools.log("配置已更新: %s" % json.dumps(patch, ensure_ascii=False)[:400])
            return self._ok(
                {
                    "config": public_config(),
                    "output_dir": cfg.get("output_dir", ""),
                }
            )
        if path == "/api/scan":
            cfg = tools.load_config()
            raw_paths = body.get("paths")
            roots = []
            if isinstance(raw_paths, list) and raw_paths:
                for item in raw_paths:
                    if isinstance(item, str) and item:
                        roots.append(item)
            if not roots:
                roots = cfg.get("scan_paths") or []
            if not roots:
                roots = (cfg.get("_authorized_paths") or []) + (cfg.get("_share_paths") or [])
            roots = [r for r in roots if os.path.isdir(r)]
            if not roots:
                return self._err("没有可扫描的目录，请先在设置中添加扫描目录，或在飞牛中为该应用授权文件夹")
            for r in roots:
                if not is_allowed(r):
                    return self._err("目录未授权：%s" % r, 403)
            depth = int(body.get("depth") or cfg.get("scan_depth") or 4)
            discs = scanner.scan_roots(roots, depth=depth)
            tools.log("扫描完成，目录 %s，发现 %d 个候选" % (roots, len(discs)))
            return self._ok({"roots": roots, "discs": discs, "count": len(discs)})
        if path == "/api/jobs":
            discs = body.get("discs")
            if not isinstance(discs, list) or not discs:
                return self._err("请先选择要转换的光盘")
            created = []
            for disc in discs:
                if not isinstance(disc, dict):
                    continue
                src = disc.get("path") or ""
                if not src or not os.path.exists(src):
                    continue
                if not is_allowed(src):
                    continue
                created.append(
                    manager.create(
                        {
                            "name": scanner.safe_name(disc.get("name") or os.path.basename(src)),
                            "type": disc.get("type") or ("iso" if src.lower().endswith(".iso") else "bdmv"),
                            "path": src,
                        }
                    )
                )
            if not created:
                return self._err("没有可提交的任务（路径不存在或未授权）")
            return self._ok({"created": created})
        if path.startswith("/api/jobs/"):
            parts = [p for p in path.split("/") if p]
            # /api/jobs/<id>/<action>
            if len(parts) == 4:
                job_id, action = parts[2], parts[3]
                if action == "cancel":
                    return self._ok({"canceled": manager.cancel(job_id)})
                if action == "retry":
                    job = manager.retry(job_id)
                    return self._ok({"job": job}) if job else self._err("任务不存在", 404)
                if action == "delete":
                    return self._ok({"deleted": manager.remove(job_id)})
            return self._err("接口不存在", 404)
        self._err("接口不存在", 404)

    # ---- 静态文件
    def _static(self, path: str) -> None:
        rel = path.lstrip("/") or "index.html"
        target = os.path.normpath(os.path.join(WWW_DIR, rel))
        if not target.startswith(os.path.realpath(WWW_DIR)) and not target.startswith(WWW_DIR):
            return self._err("非法路径", 403)
        if not os.path.isfile(target):
            target = os.path.join(WWW_DIR, "index.html")
            if not os.path.isfile(target):
                return self._err("应用界面文件缺失", 404)
        try:
            with open(target, "rb") as f:
                body = f.read()
        except OSError:
            return self._err("无法读取文件", 500)
        ext = os.path.splitext(target)[1].lower()
        self._send(200, body, MIME.get(ext, "application/octet-stream"))


if hasattr(socketserver, "UnixStreamServer"):

    class UnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
        daemon_threads = True
        allow_reuse_address = True
        request_queue_size = 64

else:  # Windows 等无 Unix domain socket 的平台
    UnixHTTPServer = None  # type: ignore


def main() -> int:
    global manager
    tools.ensure_dirs()
    cfg = tools.load_config()
    manager = jobs_mod.JobManager(workers=int(cfg.get("max_concurrent") or 1))

    if HTTP_PORT:
        httpd = ThreadingHTTPServer((HTTP_HOST, int(HTTP_PORT)), Handler)
        tools.log("以 TCP 模式启动：http://%s:%s" % (HTTP_HOST, HTTP_PORT))
        print("listening on %s:%s" % (HTTP_HOST, HTTP_PORT), flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
        return 0

    if UnixHTTPServer is None:
        tools.log("当前平台不支持 Unix socket 服务，请通过 BRS_HTTP_PORT 以 TCP 模式启动")
        print("Unix socket is not supported on this platform; set BRS_HTTP_PORT", flush=True)
        return 1

    socket_path = SOCKET_PATH or os.path.join(tools.DATA_DIR, "app.sock")
    if os.path.exists(socket_path):
        try:
            os.remove(socket_path)
        except OSError:
            pass
    httpd = UnixHTTPServer(socket_path, Handler)
    try:
        os.chmod(socket_path, 0o666)
    except OSError:
        pass
    tools.log("服务已启动，socket=%s prefix=%s" % (socket_path, PREFIX))
    print("listening on unix:%s" % socket_path, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        try:
            os.remove(socket_path)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())