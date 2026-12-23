#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""原盘 / 镜像扫描与光盘名称解析。

支持对象：
  * 蓝光原盘文件夹（含 BDMV 子目录）
  * ISO 镜像（.iso），有 7z 时可读取内部卷名与流文件
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Dict, Iterable, List, Optional

from . import tools

SKIP_DIR_NAMES = {
    "@appconf", "@appdata", "@apphome", "@apptemp", "@appcenter", "@recycle",
    "$RECYCLE.BIN", "System Volume Information", "lost+found", ".Trash",
}

DISC_NAME_RE = re.compile(r"<di:name>\s*([^<]*?)\s*</di:name>", re.S)
ILLEGAL_RE = re.compile(r'[\\/:*?"<>|\r\n\t]')
SIZE_RE = re.compile(r"^Size = (\d+)$", re.M)


def safe_name(raw: str, fallback: str = "未命名光盘") -> str:
    name = ILLEGAL_RE.sub(" ", (raw or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" .")
    if len(name) > 120:
        name = name[:120].rstrip()
    return name or fallback


def stable_id(path: str) -> str:
    return hashlib.sha1(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]


# ---------------------------------------------------------------- 光盘名称


_NAME_CHARS = (
    set(range(0x20, 0x7F))          # ASCII 可打印
    | set(range(0xC0, 0x250))       # 带音标的拉丁字母
    | set(range(0x2B0, 0x300))      # 修饰符号
    | set(range(0x3000, 0x3040))    # 中文标点
    | set(range(0x30A0, 0x3100))    # 假名
    | set(range(0x4E00, 0xA000))    # 中日韩统一汉字
    | set(range(0xAC00, 0xD7A4))    # 韩文
    | set(range(0xFF00, 0xFFF0))    # 全角符号
)


def plausible_name(name: str) -> bool:
    """判断光盘名称是否可信，拦截编码错位产生的乱码。"""
    if not name or len(name) > 200:
        return False
    for ch in name:
        cp = ord(ch)
        if cp in (0x09, 0x0A, 0x0D):
            continue
        if 0x2000 <= cp <= 0x206F:  # 通用标点
            continue
        if cp not in _NAME_CHARS:
            return False
    return any(ch.isalnum() for ch in name)


def decode_xml_bytes(raw: bytes) -> str:
    """按蓝光标准 UTF-8 优先解码，非标准盘回退 GB18030（国内常见 DIY 盘）。"""
    for enc in ("utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "ignore")


def read_bdmv_disc_name(bdmv_dir: str) -> str:
    """读取 BDMV/META/DL/bdmt_*.xml 中的光盘名称。"""
    meta = os.path.join(bdmv_dir, "META", "DL")
    try:
        names = sorted(x for x in os.listdir(meta) if x.lower().startswith("bdmt_") and x.lower().endswith(".xml"))
    except OSError:
        return ""
    for fn in names:
        try:
            with open(os.path.join(meta, fn), "rb") as f:
                raw = f.read(200000)
        except OSError:
            continue
        text = decode_xml_bytes(raw)
        if not text:
            continue
        m = DISC_NAME_RE.search(text)
        if m:
            name = m.group(1).strip()
            if plausible_name(name):
                return name
    return ""


def disc_name_from_path(path: str) -> str:
    """从原盘路径推断名称：取 BDMV 的父目录名，若父目录即为 BDMV 则再上一层。"""
    p = path.rstrip("/")
    if os.path.basename(p).upper() == "BDMV":
        p = os.path.dirname(p)
    return safe_name(os.path.basename(p))


# ---------------------------------------------------------------- 本地原盘


def describe_bdmv(bdmv_dir: str) -> Optional[Dict[str, Any]]:
    stream_dir = os.path.join(bdmv_dir, "STREAM")
    if not os.path.isdir(stream_dir):
        return None
    total = 0
    clips: List[Dict[str, Any]] = []
    try:
        entries = list(os.scandir(stream_dir))
    except OSError:
        return None
    for entry in entries:
        if not entry.is_file() or not entry.name.lower().endswith(".m2ts"):
            continue
        try:
            size = entry.stat().st_size
        except OSError:
            continue
        total += size
        clips.append({"file": entry.name, "size": size})
    if not clips:
        return None
    clips.sort(key=lambda x: x["size"], reverse=True)
    playlist_dir = os.path.join(bdmv_dir, "PLAYLIST")
    playlists = 0
    try:
        playlists = len([x for x in os.listdir(playlist_dir) if x.lower().endswith(".mpls")])
    except OSError:
        pass
    return {
        "bdmv_dir": bdmv_dir,
        "clips": clips,
        "stream_count": len(clips),
        "total_size": total,
        "playlists": playlists,
        "disc_name_xml": read_bdmv_disc_name(bdmv_dir),
    }


# ---------------------------------------------------------------- ISO 镜像


def probe_iso(iso_path: str, sevenzip: Optional[str]) -> Dict[str, Any]:
    """用 7z 列出 ISO 内部结构，返回卷名线索与流文件清单（失败则降级）。"""
    info: Dict[str, Any] = {
        "disc_name_xml": "",
        "clips": [],
        "stream_count": 0,
        "total_size": 0,
        "playlists": 0,
        "iso_probe": False,
    }
    if not sevenzip:
        return info
    try:
        listing = tools.run_capture([sevenzip, "l", "-slt", iso_path], timeout=180)
    except tools.ToolError:
        return info
    info["iso_probe"] = True
    # 解析 -slt 输出：每项以 "Path = " 结尾，Size 字段给出大小
    current: Dict[str, Any] = {}
    entries: List[Dict[str, Any]] = []
    for line in listing.splitlines():
        if line.startswith("Path = "):
            current = {"path": line[7:].strip()}
        elif line.startswith("Size = ") and current:
            current["size"] = int(line[7:].strip() or 0)
            entries.append(current)
            current = {}
        elif line.startswith("Folder = ") and current is not None and "path" not in current:
            current["folder"] = line[9:].strip()
    clips: List[Dict[str, Any]] = []
    for item in entries:
        p = item.get("path", "").replace("\\", "/")
        upper = p.upper()
        if upper.endswith(".M2TS") and "/BDMV/STREAM/" in ("/" + upper):
            clips.append({"file": p.rsplit("/", 1)[-1], "size": item.get("size", 0), "inner_path": p})
        elif upper.endswith(".MPLS") and "/BDMV/PLAYLIST/" in ("/" + upper):
            info["playlists"] += 1
        elif upper.endswith(".XML") and "/META/DL/BDMT_" in upper:
            info.setdefault("bdmt_path", p)
    if clips:
        clips.sort(key=lambda x: x["size"], reverse=True)
        info["clips"] = clips
        info["stream_count"] = len(clips)
        info["total_size"] = sum(x["size"] for x in clips)
    bdmt = info.pop("bdmt_path", "")
    if bdmt:
        try:
            head = tools.run_capture([sevenzip, "x", "-so", iso_path, bdmt], timeout=120)
            m = DISC_NAME_RE.search(head[:200000])
            if m and plausible_name(m.group(1).strip()):
                info["disc_name_xml"] = m.group(1).strip()
        except tools.ToolError:
            pass
    return info


# ---------------------------------------------------------------- 扫描


def _iter_dirs(root: str, depth: int) -> Iterable[str]:
    """按深度遍历目录，跳过系统目录与符号链接。"""
    root = os.path.abspath(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    stack = [root]
    while stack:
        cur = stack.pop()
        yield cur
        try:
            with os.scandir(cur) as it:
                subdirs = []
                for entry in it:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                    if entry.name.startswith(".") or entry.name in SKIP_DIR_NAMES:
                        continue
                    if cur.count(os.sep) - base_depth + 1 >= depth:
                        continue
                    subdirs.append(entry.path)
        except OSError:
            continue
        stack.extend(subdirs)


def scan_roots(roots: List[str], depth: int = 4, limit: int = 400) -> List[Dict[str, Any]]:
    cfg = tools.load_config()
    sevenzip = tools.find_tool("7z", cfg.get("sevenzip_path", "")) or tools.find_tool(
        "7za", cfg.get("sevenzip_path", "")
    ) or tools.find_tool("7zz", cfg.get("sevenzip_path", ""))
    discs: List[Dict[str, Any]] = []
    seen = set()

    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for cur in _iter_dirs(root, max(1, min(depth, 12))):
            if len(discs) >= limit:
                return discs
            name = os.path.basename(cur).upper()
            if name == "BDMV":
                parent = os.path.dirname(cur)
                if parent in seen:
                    if not any(d["path"] == parent for d in discs):
                        pass
                    else:
                        continue
                if any(d["path"] == parent for d in discs):
                    continue
                info = describe_bdmv(cur)
                if not info:
                    continue
                seen.add(parent)
                disc_name = info["disc_name_xml"] or disc_name_from_path(cur)
                discs.append(
                    {
                        "id": stable_id(parent),
                        "type": "bdmv",
                        "path": parent,
                        "bdmv_dir": cur,
                        "name": safe_name(disc_name),
                        "size": info["total_size"],
                        "stream_count": info["stream_count"],
                        "playlists": info["playlists"],
                        "clips": info["clips"][:40],
                        "ready": True,
                        "note": "",
                    }
                )
            # 同一层扫描 ISO 文件
        for cur_dir in _iter_dirs(root, max(1, min(depth, 12))):
            if len(discs) >= limit:
                return discs
            try:
                with os.scandir(cur_dir) as it:
                    files = [e for e in it if e.is_file(follow_symlinks=False) and e.name.lower().endswith(".iso")]
            except OSError:
                continue
            for f in files:
                if len(discs) >= limit:
                    return discs
                if f.path in seen:
                    continue
                seen.add(f.path)
                try:
                    size = f.stat().st_size
                except OSError:
                    size = 0
                info = probe_iso(f.path, sevenzip)
                stem = os.path.splitext(f.name)[0]
                disc_name = info.get("disc_name_xml") or stem
                ready = bool(info.get("clips"))
                note = ""
                if not sevenzip:
                    note = "未检测到 7z，无法读取 ISO 内部结构；请安装 p7zip 或先挂载镜像"
                elif not ready:
                    note = "7z 未能在镜像中定位 BDMV/STREAM，可能不是蓝光镜像或镜像损坏"
                discs.append(
                    {
                        "id": stable_id(f.path),
                        "type": "iso",
                        "path": f.path,
                        "bdmv_dir": "",
                        "name": safe_name(disc_name),
                        "size": size,
                        "stream_count": info.get("stream_count", 0),
                        "playlists": info.get("playlists", 0),
                        "clips": info.get("clips", [])[:40],
                        "ready": ready,
                        "note": note,
                    }
                )
    discs.sort(key=lambda x: x["name"])
    return discs