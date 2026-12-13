"""Single-concurrency background job runner with SSE log streaming for Citeline Studio."""

from __future__ import annotations

import os
import queue
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


class JobBusyError(RuntimeError):
    """Raised when a new heavy job is requested while another job is still running."""

    def __init__(self, active_job_id: str, active_title: str) -> None:
        super().__init__(f"Another job is already running: {active_job_id} ({active_title})")
        self.active_job_id = active_job_id
        self.active_title = active_title


@dataclass
class JobRecord:
    """Persistent metadata for one serial Studio job (1 or more sequential CLI commands)."""

    job_id: str
    kind: str
    title: str
    commands: list[list[str]]
    status: str = "running"  # running | succeeded | failed | cancelled
    episode_id: str = ""
    started_at: str = ""
    finished_at: str = ""
    exit_code: int | None = None
    log_path: str = ""
    env_keys: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobManager:
    """Strictly serial subprocess job manager protecting 8GB VRAM / single-concurrency local LLM."""

    def __init__(self, jobs_dir: Path, cwd: Path) -> None:
        self.jobs_dir = Path(jobs_dir)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.cwd = Path(cwd)
        self._lock = threading.Lock()
        self._jobs: dict[str, JobRecord] = {}
        self._order: list[str] = []
        self._active_job_id: str | None = None
        self._active_proc: subprocess.Popen[str] | None = None
        self._cancel_requested: set[str] = set()
        self._subscribers: dict[str, list[queue.Queue[str | None]]] = {}

    def get_active_job(self) -> JobRecord | None:
        with self._lock:
            if not self._active_job_id:
                return None
            return self._jobs.get(self._active_job_id)

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list_jobs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            ids = list(reversed(self._order))[: max(1, limit)]
            return [self._jobs[jid].to_dict() for jid in ids if jid in self._jobs]

    def start_job(
        self,
        *,
        kind: str,
        title: str,
        commands: list[list[str]],
        episode_id: str = "",
        env_overrides: dict[str, str] | None = None,
        max_workers: int = 1,
    ) -> JobRecord:
        if not commands:
            raise ValueError("commands must not be empty")
        with self._lock:
            if self._active_job_id is not None:
                active = self._jobs[self._active_job_id]
                raise JobBusyError(active.job_id, active.title)

            job_id = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
            log_file = self.jobs_dir / f"{job_id}.log"
            log_file.write_text("", encoding="utf-8")
            rec = JobRecord(
                job_id=job_id,
                kind=kind,
                title=title,
                commands=[list(cmd) for cmd in commands],
                status="running",
                episode_id=episode_id,
                started_at=_utc_now_iso(),
                log_path=str(log_file),
                env_keys=sorted((env_overrides or {}).keys()),
            )
            self._jobs[job_id] = rec
            self._order.append(job_id)
            self._active_job_id = job_id
            self._subscribers[job_id] = []

        worker = threading.Thread(
            target=self._run_worker,
            args=(rec, dict(env_overrides or {}), max(1, min(4, int(max_workers)))),
            daemon=True,
            name=f"citeline-job-{job_id}",
        )
        worker.start()
        return rec

    def cancel_job(self, job_id: str) -> bool:
        with self._lock:
            if self._active_job_id != job_id:
                return False
            self._cancel_requested.add(job_id)
            proc = self._active_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
        return True

    def read_log_lines(self, job_id: str, tail: int = 200) -> list[str]:
        rec = self.get_job(job_id)
        if rec is None:
            return []
        p = Path(rec.log_path)
        if not p.is_file():
            return []
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-max(1, tail) :]

    def build_error_bundle(self, job_id: str, max_lines: int = 60) -> str:
        rec = self.get_job(job_id)
        if rec is None:
            return ""
        tail_lines = self.read_log_lines(job_id, tail=max_lines)
        cmd_preview = "\n".join(" ".join(c) for c in rec.commands)
        return (
            "我在 Citeline Studio 中执行任务失败，请按 WEB_AI_CONTEXT.md 帮我定位根因并给出最小化处理建议：\n\n"
            f"- 任务：{rec.title} (`{rec.kind}`, status=`{rec.status}`, exit_code=`{rec.exit_code}`)\n"
            f"- 期次：`{rec.episode_id or 'N/A'}`\n"
            f"- 执行命令：\n```powershell\n{cmd_preview}\n```\n"
            f"- 最后 {len(tail_lines)} 行日志：\n```text\n"
            + "\n".join(tail_lines)
            + "\n```\n"
        )

    def stream_lines(self, job_id: str, *, poll_timeout: float = 15.0) -> Iterator[str]:
        """Yield existing log lines followed by live lines until the job completes."""
        rec = self.get_job(job_id)
        if rec is None:
            return

        q: queue.Queue[str | None] = queue.Queue()
        with self._lock:
            already_done = rec.status != "running"
            if not already_done:
                self._subscribers.setdefault(job_id, []).append(q)
            existing = (
                Path(rec.log_path).read_text(encoding="utf-8", errors="replace").splitlines()
                if Path(rec.log_path).is_file()
                else []
            )

        for line in existing:
            yield line
        if already_done:
            return

        try:
            while True:
                try:
                    item = q.get(timeout=poll_timeout)
                except queue.Empty:
                    if self.get_job(job_id) is None or self.get_job(job_id).status != "running":  # type: ignore[union-attr]
                        break
                    yield ""  # heartbeat
                    continue
                if item is None:
                    break
                yield item
        finally:
            with self._lock:
                subs = self._subscribers.get(job_id)
                if subs and q in subs:
                    subs.remove(q)

    def _emit(self, job_id: str, log_file: Path, text: str) -> None:
        line = text.rstrip("\r\n")
        with self._lock:
            with log_file.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
            subs = list(self._subscribers.get(job_id, []))
        for q in subs:
            q.put(line)

    def _run_worker(self, rec: JobRecord, env_overrides: dict[str, str], max_workers: int = 1) -> None:
        from concurrent.futures import ThreadPoolExecutor

        log_file = Path(rec.log_path)
        env = os.environ.copy()
        env["PYTHONUTF8"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        for k, v in env_overrides.items():
            if v == "":
                env.pop(k, None)
            else:
                env[k] = v

        final_code = 0
        final_status = "succeeded"
        try:
            total = len(rec.commands)
            if max_workers > 1 and total > 1:
                self._emit(rec.job_id, log_file, f"[studio] 云端并发模式已开启（{min(max_workers, total)} 路并行，共 {total} 条）。")

                def _run_one(item: tuple[int, list[str]]) -> int:
                    idx, cmd = item
                    if rec.job_id in self._cancel_requested:
                        return -1
                    self._emit(rec.job_id, log_file, f"[studio] ({idx}/{total}) $ {' '.join(cmd)}")
                    proc = subprocess.Popen(
                        cmd,
                        cwd=str(self.cwd),
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                    )
                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        self._emit(rec.job_id, log_file, f"[{idx}/{total}] {raw_line}")
                    code = proc.wait()
                    if code != 0:
                        self._emit(rec.job_id, log_file, f"[studio] 步骤 ({idx}/{total}) 退出码 {code}。")
                    return code

                with ThreadPoolExecutor(max_workers=min(max_workers, total)) as pool:
                    codes = list(pool.map(_run_one, enumerate(rec.commands, start=1)))
                if rec.job_id in self._cancel_requested:
                    final_status = "cancelled"
                    final_code = -1
                else:
                    bad = [c for c in codes if c != 0]
                    if bad:
                        final_status = "failed"
                        final_code = bad[0]
            else:
                for idx, cmd in enumerate(rec.commands, start=1):
                    if rec.job_id in self._cancel_requested:
                        final_status = "cancelled"
                        final_code = -1
                        self._emit(rec.job_id, log_file, "[studio] 任务已由用户取消。")
                        break
                    self._emit(rec.job_id, log_file, f"[studio] ({idx}/{total}) $ {' '.join(cmd)}")
                    proc = subprocess.Popen(
                        cmd,
                        cwd=str(self.cwd),
                        env=env,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                    )
                    with self._lock:
                        self._active_proc = proc

                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        self._emit(rec.job_id, log_file, raw_line)
                    code = proc.wait()
                    with self._lock:
                        self._active_proc = None

                    if rec.job_id in self._cancel_requested:
                        final_status = "cancelled"
                        final_code = code
                        self._emit(rec.job_id, log_file, "[studio] 任务已终止。")
                        break
                    if code != 0:
                        final_status = "failed"
                        final_code = code
                        self._emit(rec.job_id, log_file, f"[studio] 步骤 ({idx}/{total}) 退出码 {code}，后续步骤已中止。")
                        break
            if final_status == "succeeded":
                self._emit(rec.job_id, log_file, f"[studio] 全部步骤已完成（{time.strftime('%H:%M:%S')}）。")
        except Exception as exc:
            final_status = "failed"
            final_code = -1
            self._emit(rec.job_id, log_file, f"[studio] 执行异常：{exc}")
        finally:
            with self._lock:
                rec.status = final_status
                rec.exit_code = final_code
                rec.finished_at = _utc_now_iso()
                self._active_proc = None
                if self._active_job_id == rec.job_id:
                    self._active_job_id = None
                self._cancel_requested.discard(rec.job_id)
                subs = list(self._subscribers.get(rec.job_id, []))
            for q in subs:
                q.put(None)
