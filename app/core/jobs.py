#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务队列：扫描结果 -> 无损 Remux 作业，含进度、取消、持久化。"""

from __future__ import annotations

import json
import os
import queue
import shutil
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from . import remux, scanner, tools

TMP_ROOT = os.path.join(tools.DATA_DIR, "tmp")
MAX_LOG_LINES = 400


def _now() -> float:
    return time.time()


class JobManager:
    def __init__(self, workers: int = 1) -> None:
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._cancel_flags: Dict[str, threading.Event] = {}
        self._workers: List[threading.Thread] = []
        self._worker_count = max(1, min(int(workers or 1), 4))
        tools.ensure_dirs()
        os.makedirs(TMP_ROOT, exist_ok=True)
        self._load_existing()
        self._start_workers()

    # ------------------------------------------------------------ 持久化

    def _job_file(self, job_id: str) -> str:
        return os.path.join(tools.JOBS_DIR, "%s.json" % job_id)

    def _log_file(self, job_id: str) -> str:
        return os.path.join(tools.LOG_DIR, "%s.log" % job_id)

    def _save(self, job: Dict[str, Any]) -> None:
        try:
            os.makedirs(tools.JOBS_DIR, exist_ok=True)
            tmp = self._job_file(job["id"]) + ".tmp"
            data = dict(job)
            data.pop("_cancel", None)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self._job_file(job["id"]))
        except OSError as exc:
            tools.log("保存任务失败 %s: %s" % (job.get("id"), exc))

    def _load_existing(self) -> None:
        try:
            files = [f for f in os.listdir(tools.JOBS_DIR) if f.endswith(".json")]
        except OSError:
            return
        for fn in files:
            try:
                with open(os.path.join(tools.JOBS_DIR, fn), "r", encoding="utf-8") as f:
                    job = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(job, dict) or "id" not in job:
                continue
            if job.get("status") in ("queued", "running"):
                job["status"] = "failed"
                job["message"] = "服务重启导致任务中断，请重新提交"
                job["finished_at"] = _now()
            self._jobs[job["id"]] = job

    # ------------------------------------------------------------ 查询

    def list(self) -> List[Dict[str, Any]]:
        with self._lock:
            jobs = list(self._jobs.values())
        jobs.sort(key=lambda j: j.get("created_at", 0), reverse=True)
        return jobs

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._jobs.get(job_id)

    def log_tail(self, job_id: str, lines: int = 200) -> List[str]:
        return tools.tail_log(self._log_file(job_id), lines)

    # ------------------------------------------------------------ 创建与操作

    def create(self, disc: Dict[str, Any]) -> Dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        job = {
            "id": job_id,
            "disc_name": disc.get("name") or "未命名光盘",
            "disc_type": disc.get("type", "bdmv"),
            "source": disc.get("path", ""),
            "status": "queued",
            "progress": 0,
            "stage": "排队中",
            "message": "",
            "videos": [],
            "track_summary": [],
            "created_at": _now(),
            "started_at": 0,
            "finished_at": 0,
        }
        with self._lock:
            self._jobs[job_id] = job
            self._cancel_flags[job_id] = threading.Event()
        self._save(job)
        self._append_log(job_id, "任务已创建：%s (%s)" % (job["disc_name"], job["source"]))
        self._queue.put(job_id)
        return job

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            job = self._jobs.get(job_id)
            flag = self._cancel_flags.get(job_id)
            if not job:
                return False
            if job["status"] == "queued":
                job["status"] = "canceled"
                job["stage"] = "已取消"
                job["finished_at"] = _now()
                self._save(job)
                if flag:
                    flag.set()
                return True
            if job["status"] == "running" and flag:
                flag.set()
                job["message"] = "正在取消..."
                self._save(job)
                return True
        return False

    def remove(self, job_id: str) -> bool:
        self.cancel(job_id)
        with self._lock:
            job = self._jobs.pop(job_id, None)
            self._cancel_flags.pop(job_id, None)
        if not job:
            return False
        for path in (self._job_file(job_id), self._log_file(job_id)):
            try:
                os.remove(path)
            except OSError:
                pass
        return True

    def retry(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            job = self._jobs.get(job_id)
        if not job:
            return None
        return self.create({"name": job["disc_name"], "type": job["disc_type"], "path": job["source"]})

    # ------------------------------------------------------------ 内部

    def _append_log(self, job_id: str, message: str) -> None:
        tools.log(message, name="%s.log" % job_id)

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return
            job.update(fields)
            self._save(job)

    def _start_workers(self) -> None:
        for idx in range(self._worker_count):
            t = threading.Thread(target=self._worker_loop, name="brs-worker-%d" % idx, daemon=True)
            t.start()
            self._workers.append(t)

    def _worker_loop(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                job = self.get(job_id)
                if not job or job["status"] == "canceled":
                    continue
                self._run(job)
            except Exception as exc:  # 兜底，避免工作线程退出
                self._update(job_id, status="failed", stage="失败", message="未预期错误: %s" % exc, finished_at=_now())
                self._append_log(job_id, "未预期错误: %s" % exc)
            finally:
                self._queue.task_done()

    # ------------------------------------------------------------ 主流程

    def _run(self, job: Dict[str, Any]) -> None:
        job_id = job["id"]
        cfg = tools.load_config()
        cancel = self._cancel_flags.get(job_id) or threading.Event()
        self._cancel_flags[job_id] = cancel

        def cancelled() -> bool:
            return cancel.is_set()

        def fail(msg: str) -> None:
            self._append_log(job_id, "失败: " + msg)
            self._update(job_id, status="failed", stage="失败", message=msg, finished_at=_now())

        mkvmerge = tools.find_tool("mkvmerge", cfg.get("mkvmerge_path", ""))
        if not mkvmerge:
            fail("未检测到 mkvmerge，请先在设置中安装或指定 MKVToolNix 的 mkvmerge 路径")
            return

        self._update(job_id, status="running", stage="准备中", started_at=_now(), message="")
        self._append_log(job_id, "开始处理：%s" % job["source"])

        # 输出固定写入镜像所在文件夹，文件名与镜像同名（去掉 .iso 等扩展名）
        src_path = str(job.get("source") or "").rstrip("/")
        out_root = os.path.dirname(src_path) or "/"
        if os.path.isdir(src_path):
            out_stem = os.path.basename(src_path)
        else:
            out_stem = os.path.splitext(os.path.basename(src_path))[0]
        out_stem = out_stem or str(job.get("disc_name") or "output")
        try:
            os.makedirs(out_root, exist_ok=True)
        except OSError as exc:
            fail("无法访问镜像所在目录 %s: %s" % (out_root, exc))
            return
        if not os.access(out_root, os.W_OK):
            fail("镜像所在目录不可写：%s（请检查该目录的权限归属）" % out_root)
            return

        tmp_dir = os.path.join(TMP_ROOT, job_id)
        try:
            clips = self._collect_clips(job, cfg, tmp_dir, cancelled)
            if clips is None:
                if cancelled():
                    self._update(job_id, status="canceled", stage="已取消", finished_at=_now())
                return

            # 0) 空间预检查：Remux 不重编码，输出体积与源基本一致
            total_src = sum(int(c.get("size") or 0) for c in clips)
            if total_src:
                try:
                    import shutil as _shutil

                    free = _shutil.disk_usage(out_root).free
                    need = int(total_src * 1.05)
                    self._append_log(
                        job_id,
                        "空间检查：可用 %s，预计需要 %s"
                        % (tools.human_size(free), tools.human_size(need)),
                    )
                    if free < need:
                        fail(
                            "输出目录剩余空间不足：需要约 %s，当前可用 %s，请更换输出目录或清理空间"
                            % (tools.human_size(need), tools.human_size(free))
                        )
                        return
                except OSError:
                    pass

            # 1) 分析并筛选正片
            self._update(job_id, stage="分析轨道", progress=2)
            analyzed: List[Dict[str, Any]] = []
            for clip in clips:
                if cancelled():
                    self._update(job_id, status="canceled", stage="已取消", finished_at=_now())
                    return
                try:
                    info = remux.analyze_media(clip["path"], mkvmerge)
                except remux.MediaInfoError as exc:
                    self._append_log(job_id, "跳过 %s: %s" % (os.path.basename(clip["path"]), exc))
                    continue
                dur = remux.duration_seconds(info)
                has_video = any(t.get("type") == "video" for t in info.get("tracks", []))
                if not has_video:
                    continue
                analyzed.append({"clip": clip, "info": info, "duration": dur})

            if not analyzed:
                fail("未在主视频流中找到可转换的视频轨道")
                return

            min_seconds = max(0, int(float(cfg.get("min_duration_minutes", 20)) * 60))
            qualified = [a for a in analyzed if a["duration"] >= min_seconds] or analyzed
            if cfg.get("keep_largest_only"):
                qualified = [max(qualified, key=lambda a: a["duration"])]
            qualified.sort(key=lambda a: a["clip"]["name"] if "name" in a["clip"] else a["clip"]["path"])

            total = len(qualified)
            self._append_log(
                job_id,
                "识别到 %d 个待转换视频（候选 %d 个），输出目录：%s，文件名：%s.mkv"
                % (total, len(analyzed), out_root, out_stem),
            )

            produced: List[Dict[str, Any]] = []
            summaries: List[Dict[str, Any]] = []
            for idx, item in enumerate(qualified, start=1):
                if cancelled():
                    self._update(job_id, status="canceled", stage="已取消", finished_at=_now())
                    return
                info = item["info"]
                picked = remux.pick_tracks(info, cfg)
                summaries = remux.summarize_tracks(info)
                if total > 1:
                    out_name = "%s - %02d.mkv" % (out_stem, idx)
                else:
                    out_name = out_stem + ".mkv"
                out_file = remux.unique_path(os.path.join(out_root, out_name))
                cmd = remux.build_command(mkvmerge, [item["clip"]["path"]], out_file, picked, cfg)
                self._append_log(job_id, "执行: " + " ".join(cmd))
                self._update(
                    job_id,
                    stage="转换中 %d/%d" % (idx, total),
                    progress=int((idx - 1) / total * 100),
                    track_summary=summaries,
                )

                base_progress = (idx - 1) / total * 100.0
                span = 100.0 / total

                def on_progress(pct: int, base=base_progress, sp=span) -> None:
                    self._update(job_id, progress=int(base + sp * pct / 100.0))

                def on_log(line: str) -> None:
                    self._append_log(job_id, line)

                rc = remux.execute_remux(cmd, on_progress, on_log, cancel)
                if cancelled():
                    self._update(job_id, status="canceled", stage="已取消", finished_at=_now())
                    return
                if rc not in (0, 1):
                    fail("mkvmerge 返回错误码 %d，详见任务日志" % rc)
                    return
                if not os.path.exists(out_file):
                    fail("输出文件未生成：%s" % out_file)
                    return
                size = os.path.getsize(out_file)
                produced.append(
                    {
                        "file": out_file,
                        "size": size,
                        "size_text": tools.human_size(size),
                        "duration": round(item["duration"], 1),
                    }
                )
                self._append_log(job_id, "完成：%s（%s）" % (out_file, tools.human_size(size)))

            if cfg.get("delete_source") and produced:
                if job["disc_type"] == "iso" and os.path.isfile(job["source"]):
                    try:
                        os.remove(job["source"])
                        self._append_log(job_id, "已按设置删除源镜像：%s" % job["source"])
                    except OSError as exc:
                        self._append_log(job_id, "删除源镜像失败：%s" % exc)
                elif job["disc_type"] == "bdmv" and os.path.isdir(job["source"]):
                    try:
                        shutil.rmtree(job["source"])
                        self._append_log(job_id, "已按设置删除源原盘目录：%s" % job["source"])
                    except OSError as exc:
                        self._append_log(job_id, "删除源原盘目录失败：%s" % exc)

            self._update(
                job_id,
                status="done",
                stage="已完成",
                progress=100,
                videos=produced,
                finished_at=_now(),
                message="共生成 %d 个视频文件" % len(produced) if produced else "未生成文件",
            )
            self._append_log(job_id, "任务完成，共 %d 个文件" % len(produced))
        finally:
            if os.path.isdir(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)

    # ------------------------------------------------------------ 素材收集

    def _collect_clips(
        self,
        job: Dict[str, Any],
        cfg: Dict[str, Any],
        tmp_dir: str,
        cancelled,
    ) -> Optional[List[Dict[str, Any]]]:
        job_id = job["id"]
        source = job["source"]

        if job["disc_type"] == "bdmv":
            stream_dir = os.path.join(source, "BDMV", "STREAM")
            if not os.path.isdir(stream_dir):
                stream_dir = os.path.join(source, "STREAM")
            if not os.path.isdir(stream_dir):
                self._update(job_id, status="failed", stage="失败", message="未找到 BDMV/STREAM 目录", finished_at=_now())
                return None
            clips = []
            try:
                for entry in os.scandir(stream_dir):
                    if entry.is_file() and entry.name.lower().endswith(".m2ts"):
                        try:
                            clips.append({"path": entry.path, "name": entry.name, "size": entry.stat().st_size})
                        except OSError:
                            continue
            except OSError as exc:
                self._update(job_id, status="failed", stage="失败", message="无法读取流目录: %s" % exc, finished_at=_now())
                return None
            if not clips:
                self._update(job_id, status="failed", stage="失败", message="BDMV/STREAM 内没有 m2ts 文件", finished_at=_now())
                return None
            clips.sort(key=lambda c: c["size"], reverse=True)
            return clips[:40]

        # ISO 镜像：依赖 7z 提取
        sevenzip = tools.find_tool("7z", cfg.get("sevenzip_path", "")) or tools.find_tool(
            "7za", cfg.get("sevenzip_path", "")
        ) or tools.find_tool("7zz", cfg.get("sevenzip_path", ""))
        if not sevenzip:
            self._update(
                job_id,
                status="failed",
                stage="失败",
                message="处理 ISO 需要 7z（p7zip），当前未检测到；也可先挂载镜像后按原盘目录方式扫描",
                finished_at=_now(),
            )
            return None
        self._update(job_id, stage="解析镜像", progress=1)
        info = scanner.probe_iso(source, sevenzip)
        clip_list = info.get("clips", [])
        if not clip_list:
            self._update(job_id, status="failed", stage="失败", message="镜像内未定位到 BDMV/STREAM", finished_at=_now())
            return None

        os.makedirs(tmp_dir, exist_ok=True)
        extracted: List[Dict[str, Any]] = []
        # 只提取体积最大的若干候选流，避免解包整张镜像
        for clip in clip_list[:8]:
            if cancelled():
                return None
            inner = clip.get("inner_path") or ("BDMV/STREAM/" + clip["file"])
            self._update(job_id, stage="提取镜像流：%s" % clip["file"], progress=1)
            self._append_log(job_id, "从镜像提取 %s（%s）" % (inner, tools.human_size(clip.get("size", 0))))
            try:
                tools.run_capture([sevenzip, "e", "-y", "-o" + tmp_dir, source, inner], timeout=7200)
            except tools.ToolError as exc:
                self._append_log(job_id, "提取失败 %s: %s" % (inner, exc))
                continue
            local = os.path.join(tmp_dir, os.path.basename(inner))
            if os.path.exists(local):
                extracted.append({"path": local, "name": os.path.basename(inner), "size": clip.get("size", 0)})
        if not extracted:
            self._update(job_id, status="failed", stage="失败", message="镜像流提取失败，详见日志", finished_at=_now())
            return None
        extracted.sort(key=lambda c: c["size"], reverse=True)
        return extracted