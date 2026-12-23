#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mkvmerge 编排：媒体分析、轨道筛选、无损 Remux 执行（含进度与取消）。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from typing import Any, Callable, Dict, List, Optional

from . import tools

COMMENTARY_HINTS = ("commentary", "评论", "解说", "导评", "commentaire", "kommentar")
CHINESE_LANGS = {"zho", "chi", "zh", "cmn", "yue", "chs", "cht", "zh-cn", "zh-tw"}
ENGLISH_LANGS = {"eng", "en"}
ISO639_3_TO_2 = {"zho": "chi", "chi": "chi", "cmn": "chi", "yue": "chi", "eng": "eng"}


class MediaInfoError(Exception):
    pass


# ---------------------------------------------------------------- 分析


def analyze_media(path: str, mkvmerge: str, timeout: int = 180) -> Dict[str, Any]:
    """调用 mkvmerge -J 获取容器与轨道信息。"""
    try:
        out = tools.run_capture([mkvmerge, "-J", path], timeout=timeout)
    except tools.ToolError as exc:
        raise MediaInfoError(str(exc))
    try:
        data = json.loads(out)
    except ValueError:
        raise MediaInfoError("mkvmerge 输出无法解析")
    if data.get("errors"):
        raise MediaInfoError("; ".join(str(x) for x in data["errors"]))
    return data


def duration_seconds(info: Dict[str, Any]) -> float:
    try:
        return float(info.get("container", {}).get("properties", {}).get("duration", 0)) / 1e9
    except (TypeError, ValueError):
        return 0.0


def _is_commentary(track: Dict[str, Any]) -> bool:
    props = track.get("properties", {}) or {}
    text = " ".join(
        str(props.get(k, "")) for k in ("track_name", "tags", "language_ietf")
    ).lower()
    if any(h in text for h in COMMENTARY_HINTS):
        return True
    # mkvmerge 把评论轨标记在 properties.flag_commentary（部分版本）
    return bool(props.get("flag_commentary"))


def _lang(track: Dict[str, Any]) -> str:
    props = track.get("properties", {}) or {}
    lang = str(props.get("language", "") or "").lower()
    ietf = str(props.get("language_ietf", "") or "").lower()
    return ietf.split("-")[0] if ietf else lang


def _audio_rank(track: Dict[str, Any]) -> tuple:
    props = track.get("properties", {}) or {}
    channels = props.get("audio_channels") or 0
    sample_rate = props.get("audio_sampling_frequency") or 0
    bit_depth = props.get("audio_bits_per_sample") or 0
    default = 1 if props.get("default_track") else 0
    codec = str(track.get("codec", "")).lower()
    lossless = 1 if any(k in codec for k in ("truehd", "dts-hd master", "flac", "lpcm", "pcm", "mlp")) else 0
    return (lossless, channels, bit_depth, sample_rate, default)


def pick_tracks(info: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, List[int]]:
    """根据配置挑选要保留的轨道 ID。"""
    tracks = info.get("tracks", []) or []
    videos = [t for t in tracks if str(t.get("type", "")).lower() == "video"]
    audios = [t for t in tracks if str(t.get("type", "")).lower() == "audio"]
    subs = [t for t in tracks if str(t.get("type", "")).lower() in ("subtitle", "subtitles")]

    keep_video = [t["id"] for t in videos]

    if str(cfg.get("commentary", "drop")).lower() == "drop":
        audios = [t for t in audios if not _is_commentary(t)]

    keep_audio: List[int]
    if cfg.get("best_audio") and len(audios) > 1:
        # 每种语言保留规格最高的一条，避免多语言正片丢失原声/配音
        best_by_lang: Dict[str, Dict[str, Any]] = {}
        for t in audios:
            lang = _lang(t) or "und"
            cur = best_by_lang.get(lang)
            if cur is None or _audio_rank(t) > _audio_rank(cur):
                best_by_lang[lang] = t
        keep_audio = [t["id"] for t in best_by_lang.values()]
        keep_audio.sort()
    else:
        keep_audio = [t["id"] for t in audios]

    keep_subs: List[int]
    if cfg.get("simplify_subs"):
        keep_subs = [
            t["id"]
            for t in subs
            if _lang(t) in CHINESE_LANGS or _lang(t) in ENGLISH_LANGS or not _lang(t)
        ]
    else:
        keep_subs = [t["id"] for t in subs]

    return {"video": keep_video, "audio": keep_audio, "subtitle": keep_subs}


def summarize_tracks(info: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for t in info.get("tracks", []) or []:
        props = t.get("properties", {}) or {}
        rows.append(
            {
                "id": t.get("id"),
                "type": t.get("type"),
                "codec": t.get("codec"),
                "language": props.get("language", "") or props.get("language_ietf", ""),
                "name": props.get("track_name", ""),
                "channels": props.get("audio_channels", ""),
                "default": bool(props.get("default_track")),
                "commentary": _is_commentary(t),
            }
        )
    return rows


# ---------------------------------------------------------------- 输出路径


def unique_path(path: str) -> str:
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    idx = 2
    while os.path.exists("%s (%d)%s" % (base, idx, ext)):
        idx += 1
    return "%s (%d)%s" % (base, idx, ext)


def plan_output(
    output_root: str,
    disc_name: str,
    index: int,
    total: int,
    per_video_folder: bool = True,
) -> Dict[str, str]:
    """按光盘名称建目录，每个生成的视频文件独立成文件夹。

    单视频：<输出根>/<光盘名>/<光盘名>.mkv
    多视频：<输出根>/<光盘名>/<光盘名> - 01/<光盘名> - 01.mkv（per_video_folder=False 时退回同一目录）
    """
    base = os.path.join(output_root, disc_name)
    if total <= 1:
        folder = base
        filename = disc_name + ".mkv"
    else:
        filename = "%s - %02d.mkv" % (disc_name, index)
        folder = os.path.join(base, "%s - %02d" % (disc_name, index)) if per_video_folder else base
    return {"folder": folder, "file": os.path.join(folder, filename)}


# ---------------------------------------------------------------- 执行


PROGRESS_RE = re.compile(r"#GUI#progress\s+(\d+)%")
WARN_RE = re.compile(r"#GUI#warning\s+(.*)")


def build_command(
    mkvmerge: str,
    inputs: List[str],
    output: str,
    picked: Dict[str, List[int]],
    cfg: Dict[str, Any],
) -> List[str]:
    cmd = [mkvmerge, "--gui-mode", "-o", output, "--no-date"]
    if picked.get("video"):
        cmd += ["--video-tracks", ",".join(str(x) for x in picked["video"])]
    if picked.get("audio"):
        cmd += ["--audio-tracks", ",".join(str(x) for x in picked["audio"])]
    else:
        cmd += ["--no-audio"]
    if picked.get("subtitle"):
        cmd += ["--subtitle-tracks", ",".join(str(x) for x in picked["subtitle"])]
    else:
        cmd += ["--no-subtitles"]
    extra = (cfg.get("extra_args") or "").strip()
    if extra:
        cmd += extra.split()
    first = True
    for item in inputs:
        if first:
            cmd.append(item)
            first = False
        else:
            cmd.append("+")
            cmd.append(item)
    return cmd


def execute_remux(
    cmd: List[str],
    on_progress: Callable[[int], None],
    on_log: Callable[[str], None],
    cancel_event: threading.Event,
) -> int:
    """执行命令，逐行转发进度与日志，返回退出码。"""
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=1,
        universal_newlines=True,
        errors="replace",
        env=tools.tool_env(),
    )
    assert process.stdout is not None
    try:
        for line in process.stdout:
            if cancel_event.is_set():
                try:
                    process.terminate()
                except OSError:
                    pass
                break
            line = line.rstrip()
            if not line:
                continue
            m = PROGRESS_RE.search(line)
            if m:
                try:
                    on_progress(int(m.group(1)))
                except ValueError:
                    pass
                continue
            w = WARN_RE.search(line)
            if w:
                on_log("警告: " + w.group(1))
                continue
            if line.startswith("#GUI#"):
                continue
            on_log(line)
    finally:
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    return process.returncode