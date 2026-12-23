#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BluRayRemuxKit for fnOS —— FPK 构建脚本。

做两件事：
1. 调用 fnpack 打包（默认 --nosign 本地调试包）；
2. 修正 Windows 上被打成 0666 的 cmd/* 权限为 0755，并剔除 app.tgz 内的 __pycache__。

用法：
    python tools/build_fpk.py --fnpack "D:\\tools\\fnpack.exe"
    python tools/build_fpk.py --fnpack fnpack --signed --key key.pem --cert cert.pem

产物：工程根目录 BluRayRemuxKit.fpk
"""
from __future__ import annotations

import argparse
import gzip
import io
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_NAME = "BluRayRemuxKit"
OUT_NAME = PKG_NAME + ".fpk"
EXEC_DIRS = ("cmd/",)
SKIP_PARTS = ("__pycache__",)


def run_fnpack(fnpack: str, signed: bool, key: str, cert: str) -> str:
    out_path = os.path.join(ROOT, OUT_NAME)
    cmd = [fnpack, "build", "-d", ROOT]
    if signed:
        if not key or not cert:
            raise SystemExit("签名构建需要同时提供 --key 与 --cert")
        cmd += ["--key", key, "--cert", cert]
    else:
        cmd += ["--nosign"]
    print("[1/3] 执行：" + " ".join(cmd))
    proc = subprocess.run(cmd, cwd=ROOT)
    if proc.returncode != 0:
        raise SystemExit("fnpack 构建失败，退出码 %d" % proc.returncode)
    if not os.path.isfile(out_path):
        raise SystemExit("未找到构建产物：%s" % out_path)
    return out_path


def pack_app_tgz(data: bytes) -> bytes:
    """重建 app.tgz：剔除 __pycache__/*.pyc，保持其余成员不变。"""
    src = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.GNU_FORMAT) as dst:
        for m in src.getmembers():
            if any(part in m.name.split("/") for part in SKIP_PARTS) or m.name.endswith(".pyc"):
                continue
            body = src.extractfile(m).read() if m.isfile() else None
            if body is not None:
                m.size = len(body)
                dst.addfile(m, io.BytesIO(body))
            else:
                dst.addfile(m)
    src.close()
    return buf.getvalue()


def fix_permissions(fp_path: str) -> None:
    print("[2/3] 修正包内权限与缓存文件")
    src = tarfile.open(fp_path, "r:gz")
    entries = []
    for m in src.getmembers():
        body = src.extractfile(m).read() if m.isfile() else None
        if m.isfile() and m.name.startswith(EXEC_DIRS):
            m.mode = 0o755
        if m.isfile() and m.name.endswith(".tgz") and body:
            body = pack_app_tgz(body)
            m.size = len(body)
        entries.append((m, body))
    src.close()

    fd, tmp = tempfile.mkstemp(suffix=".fpk")
    os.close(fd)
    try:
        with gzip.open(tmp, "wb") as gz:
            with tarfile.open(fileobj=gz, mode="w", format=tarfile.GNU_FORMAT) as dst:
                for m, body in entries:
                    if body is not None:
                        m.size = len(body)
                        dst.addfile(m, io.BytesIO(body))
                    else:
                        dst.addfile(m)
        shutil.copyfile(tmp, fp_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def verify(fp_path: str) -> None:
    print("[3/3] 校验产物")
    size = os.path.getsize(fp_path)
    t = tarfile.open(fp_path, "r:gz")
    names = t.getnames()
    needed = ["manifest", "ICON.PNG", "ICON_256.PNG", "config/privilege", "config/resource", "cmd/main"]
    missing = [n for n in needed if n not in names]
    if missing:
        raise SystemExit("包内缺少必要文件：%s" % ", ".join(missing))
    bad = [m.name for m in t.getmembers() if m.name.startswith(EXEC_DIRS) and m.mode != 0o755]
    if bad:
        raise SystemExit("以下脚本权限不是 755：%s" % ", ".join(bad))
    tgz = t.extractfile(PKG_NAME + "/app.tgz") if PKG_NAME + "/app.tgz" in names else None
    if tgz is None and "app.tgz" in names:
        tgz = t.extractfile("app.tgz")
    if tgz is not None:
        inner = tarfile.open(fileobj=io.BytesIO(tgz.read()), mode="r:gz")
        leftover = [m.name for m in inner.getmembers() if "__pycache__" in m.name or m.name.endswith(".pyc")]
        if leftover:
            raise SystemExit("app.tgz 内仍有缓存文件：%s" % ", ".join(leftover))
    print("      产物：%s（%d 字节）" % (fp_path, size))
    print("      入口脚本权限、必要文件、缓存清理均通过。")


def main() -> int:
    ap = argparse.ArgumentParser(description="构建 BluRayRemuxKit 的 FPK 安装包")
    ap.add_argument("--fnpack", default=os.environ.get("FNPACK", "fnpack"), help="fnpack 可执行文件路径")
    ap.add_argument("--signed", action="store_true", help="生成签名包（需同时提供 --key 与 --cert）")
    ap.add_argument("--key", default="", help="开发者私钥文件")
    ap.add_argument("--cert", default="", help="开发者证书文件")
    args = ap.parse_args()

    fp = run_fnpack(args.fnpack, args.signed, args.key, args.cert)
    fix_permissions(fp)
    verify(fp)
    return 0


if __name__ == "__main__":
    sys.exit(main())
