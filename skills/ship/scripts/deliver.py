#!/usr/bin/env python3
"""Language-agnostic evidence runner, zero-Git candidate snapshotter, and comparator.

Standard library only (Python 3.9+). Stores all state strictly inside --task
outside the target repository.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import difflib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time


VERSION = 1
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_CAPTURE_BYTES = 256 * 1024
MAX_DIFF_BYTES = 16 * 1024
TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
RECORD_STATUSES = ("skipped", "inconclusive")


class DeliverError(Exception):
    """User or safety-boundary error reported as structured JSON."""


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def validate_token(value: str, label: str) -> str:
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        raise DeliverError(f"Invalid {label}: must match {TOKEN_RE.pattern}")
    return value


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_name, mode)
        except OSError:
            pass
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def atomic_write_json(path: Path, payload: object) -> None:
    encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write_bytes(path, encoded, mode=0o600)


def validate_task_outside_repo(task: Path, repo: Path) -> None:
    repo_res = repo.resolve()
    task_res = task.resolve()
    if task_res == repo_res or repo_res in task_res.parents:
        raise DeliverError(
            f"Task directory ({task_res}) must resolve outside target repository ({repo_res})"
        )


def normalize_rel_path(repo: Path, raw: str, label: str) -> str:
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise DeliverError(f"Invalid {label} path: {raw!r}")
    candidate = Path(raw)
    if candidate.is_absolute():
        raise DeliverError(f"{label} path must be repository-relative: {raw!r}")
    if ".." in candidate.parts or candidate == Path("."):
        raise DeliverError(f"{label} path cannot traverse outside repository: {raw!r}")
    repo_res = repo.resolve()
    joined = repo_res / candidate
    # Check both existing files and parents of not-yet-created files for symlink escape.
    if joined.exists() or joined.is_symlink():
        resolved = joined.resolve()
        if resolved != repo_res and repo_res not in resolved.parents:
            raise DeliverError(f"{label} path escapes repository via symlink: {raw!r}")
    else:
        ancestor = joined.parent
        while not ancestor.exists() and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        anc_res = ancestor.resolve()
        if anc_res != repo_res and repo_res not in anc_res.parents:
            raise DeliverError(f"{label} path parent escapes repository: {raw!r}")
    return candidate.as_posix()


def digest_files(repo: Path, rel_paths: list[str], *, allow_missing: bool, label: str) -> dict[str, dict[str, object]]:
    repo_res = repo.resolve()
    digests: dict[str, dict[str, object]] = {}
    for rel in sorted(set(rel_paths)):
        norm = normalize_rel_path(repo_res, rel, label)
        target = repo_res / norm
        if not target.exists():
            if not allow_missing:
                raise DeliverError(f"Missing required {label} file: {norm}")
            digests[norm] = {"exists": False, "sha256": None, "executable": None}
            continue
        if not target.is_file():
            raise DeliverError(f"{label} path must be a regular file: {norm}")
        data = target.read_bytes()
        digests[norm] = {
            "exists": True,
            "sha256": hashlib.sha256(data).hexdigest(),
            "executable": bool(target.stat().st_mode & 0o111),
        }
    return digests


def git_head(repo: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode == 0:
        head = proc.stdout.strip()
        return head or None
    return None


@contextlib.contextmanager
def task_lock(task_dir: Path, timeout: float = 10.0):
    ensure_private_dir(task_dir)
    lock_path = task_dir / ".lock"
    deadline = time.monotonic() + timeout
    with lock_path.open("a+") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as err:
                if time.monotonic() >= deadline:
                    raise DeliverError(
                        "Timed out waiting for task lock; another deliver.py command is still updating state."
                    ) from err
                time.sleep(0.01)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def load_task(task_dir: Path) -> dict[str, object]:
    path = task_dir / "task.json"
    if not path.is_file():
        return {"version": VERSION, "next_seq": 1, "checks": {}, "runs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise DeliverError(f"Cannot read task record {path}: {err}") from err
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list) or not isinstance(data.get("checks"), dict):
        raise DeliverError(f"Malformed task record: {path}")
    return data


def save_task(task_dir: Path, state: dict[str, object]) -> None:
    atomic_write_json(task_dir / "task.json", state)


def kill_process_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def wait_with_rusage(pid: int, timeout: float | None) -> tuple[bool, int | None, int | None, int | None]:
    """Wait for pid via POSIX os.wait4 to capture per-child CPU time and peak RSS.

    Returns (timed_out, returncode, cpu_ms, peak_rss_kb).
    """
    deadline = (time.monotonic() + timeout) if timeout is not None else None
    sleep_s = 0.005
    while True:
        flags = 0 if deadline is None else os.WNOHANG
        waited_pid, status, rusage = os.wait4(pid, flags)
        if waited_pid == pid:
            if os.WIFSIGNALED(status):
                rc = -os.WTERMSIG(status)
            elif os.WIFEXITED(status):
                rc = os.WEXITSTATUS(status)
            else:
                rc = -1
            cpu_ms = int(round((rusage.ru_utime + rusage.ru_stime) * 1000))
            raw_rss = int(rusage.ru_maxrss)
            # macOS reports ru_maxrss in bytes; Linux reports KiB.
            peak_rss_kb = int(round(raw_rss / 1024)) if sys.platform == "darwin" else raw_rss
            return False, rc, cpu_ms, peak_rss_kb
        assert deadline is not None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True, None, None, None
        time.sleep(min(sleep_s, remaining))
        sleep_s = min(sleep_s * 1.5, 0.025)


def exec_bounded(argv: list[str], cwd: Path, timeout: float, max_bytes: int) -> dict[str, object]:
    if not argv:
        raise DeliverError("Command argv cannot be empty")
    if timeout <= 0:
        raise DeliverError("Timeout must be positive")
    if max_bytes <= 0:
        raise DeliverError("Max capture bytes must be positive")

    started = time.monotonic()
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as err:
        return {
            "status": "unavailable",
            "exit_code": None,
            "signal": None,
            "error": f"{type(err).__name__}: {err}",
            "duration_ms": int((time.monotonic() - started) * 1000),
            "cpu_ms": None,
            "peak_rss_kb": None,
            "captured": b"",
            "total_bytes": 0,
            "truncated": False,
        }

    captured = bytearray()
    total_bytes = 0
    truncated = False
    read_error: list[BaseException] = []

    def drain() -> None:
        nonlocal total_bytes, truncated
        assert proc.stdout is not None
        try:
            while True:
                chunk = proc.stdout.read(8192)
                if not chunk:
                    break
                total_bytes += len(chunk)
                remaining = max_bytes - len(captured)
                if remaining > 0:
                    captured.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    truncated = True
        except BaseException as err:  # pragma: no cover - defensive
            read_error.append(err)
        finally:
            try:
                proc.stdout.close()
            except OSError:
                pass

    reader = threading.Thread(target=drain, name="deliver-drain", daemon=True)
    reader.start()

    deadline = started + timeout
    timed_out = False
    interrupted = False
    rc: int | None = None
    cpu_ms: int | None = None
    peak_rss_kb: int | None = None

    try:
        timed_out, rc, cpu_ms, peak_rss_kb = wait_with_rusage(proc.pid, timeout)
        if timed_out:
            kill_process_group(proc.pid)
            _, rc, cpu_ms, peak_rss_kb = wait_with_rusage(proc.pid, None)
            proc.returncode = rc if rc is not None else -signal.SIGKILL
            reader.join(timeout=2.0)
        else:
            proc.returncode = rc if rc is not None else 0
            # Wait for stdout EOF in case a lingering grandchild kept the pipe open.
            rem = max(0.0, deadline - time.monotonic())
            reader.join(timeout=rem)
            if reader.is_alive():
                timed_out = True
                kill_process_group(proc.pid)
                reader.join(timeout=2.0)
    except KeyboardInterrupt:
        interrupted = True
        kill_process_group(proc.pid)
        if proc.returncode is None:
            try:
                _, rc, cpu_ms, peak_rss_kb = wait_with_rusage(proc.pid, None)
                proc.returncode = rc if rc is not None else -signal.SIGKILL
            except ChildProcessError:
                proc.returncode = -signal.SIGKILL
        reader.join(timeout=2.0)
    finally:
        # Clean up any surviving process group members on abnormal exit or timeout.
        if timed_out or interrupted or reader.is_alive():
            kill_process_group(proc.pid)
            if proc.stdout and not proc.stdout.closed:
                try:
                    proc.stdout.close()
                except OSError:
                    pass

    duration_ms = int((time.monotonic() - started) * 1000)
    if interrupted:
        status = "interrupted"
        exit_code = None
        sig = None
    elif timed_out:
        status = "timeout"
        exit_code = None
        sig = None
    elif proc.returncode is not None and proc.returncode < 0:
        status = "signaled"
        exit_code = proc.returncode
        sig = -proc.returncode
    else:
        status = "completed"
        exit_code = proc.returncode
        sig = None

    return {
        "status": status,
        "exit_code": exit_code,
        "signal": sig,
        "error": str(read_error[0]) if read_error else None,
        "duration_ms": duration_ms,
        "cpu_ms": cpu_ms,
        "peak_rss_kb": peak_rss_kb,
        "captured": bytes(captured),
        "total_bytes": total_bytes,
        "truncated": truncated,
    }


def save_snapshot(task_dir: Path, snap_rel: str, repo: Path, rel_sources: list[str]) -> dict[str, object]:
    snap_dir = task_dir / snap_rel
    ensure_private_dir(snap_dir)
    repo_res = repo.resolve()
    manifest: dict[str, dict[str, object]] = {}
    for rel in sorted(set(rel_sources)):
        norm = normalize_rel_path(repo_res, rel, "source")
        src = repo_res / norm
        if not src.exists():
            manifest[norm] = {"exists": False, "sha256": None, "mode": None}
            continue
        data = src.read_bytes()
        mode = src.stat().st_mode & 0o777
        dest = snap_dir / "files" / norm
        atomic_write_bytes(dest, data, mode=0o600)
        manifest[norm] = {
            "exists": True,
            "sha256": hashlib.sha256(data).hexdigest(),
            "mode": mode,
        }
    atomic_write_json(snap_dir / "manifest.json", manifest)
    return {"dir": snap_rel, "files": manifest}


def restore_snapshot(task_dir: Path, snap_rel: str, repo: Path) -> dict[str, object]:
    snap_dir = task_dir / snap_rel
    manifest_path = snap_dir / "manifest.json"
    if not manifest_path.is_file():
        raise DeliverError(f"Snapshot manifest missing: {snap_rel}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    repo_res = repo.resolve()
    restored: list[str] = []
    removed: list[str] = []
    for rel, info in sorted(manifest.items()):
        norm = normalize_rel_path(repo_res, rel, "source")
        target = repo_res / norm
        if not info["exists"]:
            if target.exists():
                target.unlink()
                removed.append(norm)
            continue
        blob_path = snap_dir / "files" / norm
        if not blob_path.is_file():
            raise DeliverError(f"Snapshot payload missing for {norm}")
        data = blob_path.read_bytes()
        actual_sha = hashlib.sha256(data).hexdigest()
        if actual_sha != info["sha256"]:
            raise DeliverError(f"Snapshot integrity mismatch for {norm}")
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, data, mode=info["mode"] or 0o644)
        post_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        if post_sha != info["sha256"]:
            raise DeliverError(f"Post-restore verification failed for {norm}")
        restored.append(norm)
    return {"snapshot": snap_rel, "restored": restored, "removed": removed}


def load_run_record(task_dir: Path, entry: dict[str, object]) -> dict[str, object]:
    path = task_dir / str(entry["file"])
    if not path.is_file():
        raise DeliverError(f"Missing run record: {entry['file']}")
    return json.loads(path.read_text(encoding="utf-8"))


def find_latest_entry(
    state: dict[str, object],
    check_id: str,
    stage_spec: str,
    *,
    require_snapshot: bool = False,
) -> dict[str, object] | None:
    if ":" in stage_spec:
        stage, name = stage_spec.split(":", 1)
    else:
        stage, name = stage_spec, None
    runs = state["runs"]
    assert isinstance(runs, list)
    for entry in reversed(runs):
        if entry.get("id") != check_id:
            continue
        if entry.get("stage") != stage:
            continue
        if name is not None and entry.get("name") != name:
            continue
        if require_snapshot and not entry.get("has_snapshot"):
            continue
        return entry
    return None


def max_indent_width(text: str) -> int:
    widest = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))
        if indent > widest:
            widest = indent
    return widest


def dup_window_count(texts: list[str], window: int = 3) -> int:
    seen: dict[tuple[str, ...], int] = {}
    for text in texts:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        for idx in range(len(lines) - window + 1):
            key = tuple(lines[idx : idx + window])
            seen[key] = seen.get(key, 0) + 1
    return sum(count - 1 for count in seen.values() if count > 1)


def compute_snapshot_leads(
    task_dir: Path,
    from_snap: str,
    to_snap: str,
    from_label: str,
    to_label: str,
    *,
    include_diff: bool = True,
    diff_out_path: Path | None = None,
) -> dict[str, object]:
    from_dir = task_dir / from_snap
    to_dir = task_dir / to_snap
    from_manifest = json.loads((from_dir / "manifest.json").read_text(encoding="utf-8"))
    to_manifest = json.loads((to_dir / "manifest.json").read_text(encoding="utf-8"))
    all_files = sorted(set(from_manifest) | set(to_manifest))

    files_changed = 0
    lines_added = 0
    lines_removed = 0
    before_texts: list[str] = []
    after_texts: list[str] = []
    diff_chunks: list[str] = []

    for rel in all_files:
        f_info = from_manifest.get(rel, {"exists": False})
        t_info = to_manifest.get(rel, {"exists": False})
        f_bytes = (from_dir / "files" / rel).read_bytes() if f_info.get("exists") else b""
        t_bytes = (to_dir / "files" / rel).read_bytes() if t_info.get("exists") else b""
        f_text = f_bytes.decode("utf-8", errors="replace")
        t_text = t_bytes.decode("utf-8", errors="replace")
        if f_info.get("exists"):
            before_texts.append(f_text)
        if t_info.get("exists"):
            after_texts.append(t_text)
        if f_bytes != t_bytes:
            files_changed += 1
            diff_lines = list(
                difflib.unified_diff(
                    f_text.splitlines(),
                    t_text.splitlines(),
                    fromfile=f"a/{rel} ({from_label})",
                    tofile=f"b/{rel} ({to_label})",
                    lineterm="",
                )
            )
            for dl in diff_lines:
                if dl.startswith("+") and not dl.startswith("+++"):
                    lines_added += 1
                elif dl.startswith("-") and not dl.startswith("---"):
                    lines_removed += 1
            if diff_lines:
                diff_chunks.append("\n".join(diff_lines))

    full_diff = "\n".join(diff_chunks)
    diff_bytes = full_diff.encode("utf-8")
    if diff_out_path is not None:
        atomic_write_bytes(diff_out_path, diff_bytes, mode=0o600)

    max_before = max((max_indent_width(t) for t in before_texts), default=0)
    max_after = max((max_indent_width(t) for t in after_texts), default=0)
    dup_before = dup_window_count(before_texts)
    dup_after = dup_window_count(after_texts)

    leads: dict[str, object] = {
        "files_changed": files_changed,
        "lines_added": lines_added,
        "lines_removed": lines_removed,
        "net_lines": lines_added - lines_removed,
        "max_indent_before": max_before,
        "max_indent_after": max_after,
        "max_indent_delta": max_after - max_before,
        "dup_block_before": dup_before,
        "dup_block_after": dup_after,
        "dup_block_delta": dup_after - dup_before,
        "diff_bytes": len(diff_bytes),
    }
    if diff_out_path is not None:
        leads["diff_path"] = str(diff_out_path)
    if include_diff:
        diff_truncated = len(diff_bytes) > MAX_DIFF_BYTES
        inline_diff = (
            diff_bytes[:MAX_DIFF_BYTES].decode("utf-8", errors="ignore")
            if diff_truncated
            else full_diff
        )
        leads["unified_diff"] = inline_diff
        leads["diff_truncated"] = diff_truncated
    return leads


def evaluate_expectation(
    expected: str | None,
    match_pattern: str | None,
    status: str,
    exit_code: int | None,
    captured_bytes: bytes,
) -> tuple[bool | None, bool | None]:
    match_ok: bool | None = None
    if match_pattern is not None:
        text = captured_bytes.decode("utf-8", errors="replace")
        match_ok = re.search(match_pattern, text) is not None

    if expected is None:
        return match_ok, None

    if status != "completed" or exit_code is None:
        return match_ok, False

    if expected == "pass":
        ok = exit_code == 0 and (match_ok is not False)
    else:
        ok = exit_code != 0 and (match_ok is not False)
    return match_ok, ok


def run_single_check(
    task_dir: Path,
    *,
    check_id: str,
    stage: str,
    name: str | None,
    repo: Path,
    argv: list[str],
    sources: list[str],
    checks: list[str],
    covers: list[str],
    timeout: float,
    max_bytes: int,
    expected: str | None,
    match_pattern: str | None,
    restore_after: bool,
    restore_from: str,
) -> dict[str, object]:
    validate_task_outside_repo(task_dir, repo)
    repo_res = repo.resolve()
    if not repo_res.is_dir():
        raise DeliverError(f"Repository directory does not exist: {repo_res}")

    norm_sources = sorted({normalize_rel_path(repo_res, p, "source") for p in sources})
    norm_checks = sorted({normalize_rel_path(repo_res, p, "check") for p in checks})
    norm_covers = sorted({validate_token(c, "criterion") for c in covers})

    before_sources = digest_files(repo_res, norm_sources, allow_missing=True, label="source")
    before_checks = digest_files(repo_res, norm_checks, allow_missing=False, label="check")
    head = git_head(repo_res)

    # Phase A (locked, <5ms): allocate sequence number, cache definition, write placeholder.
    with task_lock(task_dir):
        state = load_task(task_dir)
        restore_snap_rel: str | None = None
        if restore_after:
            snap_entry = find_latest_entry(state, check_id, restore_from, require_snapshot=True)
            if snap_entry is None:
                raise DeliverError(
                    f"--restore-after requires an existing snapshot for check '{check_id}' stage '{restore_from}'"
                )
            snap_record = load_run_record(task_dir, snap_entry)
            restore_snap_rel = str(snap_record["snapshot"])

        seq = int(state["next_seq"])
        state["next_seq"] = seq + 1

        checks_map = state["checks"]
        assert isinstance(checks_map, dict)
        if check_id not in checks_map:
            checks_map[check_id] = {
                "repo": str(repo_res),
                "argv": list(argv),
                "sources": norm_sources,
                "checks": norm_checks,
                "covers": norm_covers,
                "timeout": timeout,
            }
        elif norm_covers:
            existing_covers = set(checks_map[check_id].get("covers", []))
            checks_map[check_id]["covers"] = sorted(existing_covers | set(norm_covers))

        slug = f"{seq:04d}-{stage}-{check_id}" + (f"-{name}" if name else "")
        run_rel = f"runs/{slug}.json"
        log_rel = f"runs/{slug}.log"
        run_path = task_dir / run_rel
        log_path = task_dir / log_rel

        placeholder: dict[str, object] = {
            "seq": seq,
            "id": check_id,
            "stage": stage,
            "name": name,
            "kind": "exec",
            "repo": str(repo_res),
            "git_head": head,
            "argv": list(argv),
            "covers": norm_covers or list(checks_map[check_id].get("covers", [])),
            "timeout": timeout,
            "started_at": now_iso(),
            "finished_at": None,
            "status": "interrupted",
            "exit_code": None,
            "signal": None,
            "error": "Execution did not finish",
            "duration_ms": 0,
            "cpu_ms": None,
            "peak_rss_kb": None,
            "expected": expected,
            "match": match_pattern,
            "match_ok": None,
            "expected_met": False if expected is not None else None,
            "before": {"sources": before_sources, "checks": before_checks},
            "after": None,
            "inputs_stable": False,
            "mutated_during_run": [],
            "log_path": str(log_path),
            "total_bytes": 0,
            "truncated": False,
            "excerpt": "",
            "snapshot": None,
            "restored_after": None,
        }
        atomic_write_json(run_path, placeholder)
        runs_list = state["runs"]
        assert isinstance(runs_list, list)
        runs_list.append(
            {
                "seq": seq,
                "id": check_id,
                "stage": stage,
                "name": name,
                "kind": "exec",
                "file": run_rel,
                "has_snapshot": False,
            }
        )
        save_task(task_dir, state)

    # Phase B (unlocked): execute child process so parallel swarm workers run concurrently.
    restored_info: dict[str, object] | None = None
    try:
        result = exec_bounded(argv, repo_res, timeout, max_bytes)
        after_sources = digest_files(repo_res, norm_sources, allow_missing=True, label="source")
        after_checks = digest_files(repo_res, norm_checks, allow_missing=True, label="check")
    finally:
        if restore_after and restore_snap_rel is not None:
            restored_info = restore_snapshot(task_dir, restore_snap_rel, repo_res)

    mutated: list[str] = []
    for path_key in sorted(set(before_sources) | set(after_sources)):
        if before_sources.get(path_key) != after_sources.get(path_key):
            mutated.append(f"source:{path_key}")
    for path_key in sorted(set(before_checks) | set(after_checks)):
        if before_checks.get(path_key) != after_checks.get(path_key):
            mutated.append(f"check:{path_key}")
    inputs_stable = len(mutated) == 0

    captured = result["captured"]
    assert isinstance(captured, bytes)
    atomic_write_bytes(log_path, captured, mode=0o600)
    tail_text = captured[-2000:].decode("utf-8", errors="replace")

    match_ok, expected_met = evaluate_expectation(
        expected,
        match_pattern,
        str(result["status"]),
        result["exit_code"] if isinstance(result["exit_code"], int) else None,
        captured,
    )

    should_snapshot = (
        inputs_stable
        and bool(norm_sources)
        and not restore_after
        and (
            stage == "baseline"
            or (
                stage in ("candidate", "refined")
                and result["status"] == "completed"
                and result["exit_code"] == 0
            )
        )
    )
    snapshot_rel: str | None = None
    if should_snapshot:
        snap_rel = f"snapshots/{slug}"
        save_snapshot(task_dir, snap_rel, repo_res, norm_sources)
        snapshot_rel = snap_rel

    record = {
        **placeholder,
        "finished_at": now_iso(),
        "status": result["status"],
        "exit_code": result["exit_code"],
        "signal": result["signal"],
        "error": result["error"],
        "duration_ms": result["duration_ms"],
        "cpu_ms": result["cpu_ms"],
        "peak_rss_kb": result["peak_rss_kb"],
        "match_ok": match_ok,
        "expected_met": expected_met,
        "after": {"sources": after_sources, "checks": after_checks},
        "inputs_stable": inputs_stable,
        "mutated_during_run": mutated,
        "total_bytes": result["total_bytes"],
        "truncated": result["truncated"],
        "excerpt": tail_text,
        "snapshot": snapshot_rel,
        "restored_after": restored_info,
    }
    atomic_write_json(run_path, record)

    # Phase C (locked, <5ms): update snapshot flag in task.json if snapshot was saved.
    if snapshot_rel is not None:
        with task_lock(task_dir):
            fresh_state = load_task(task_dir)
            for item in fresh_state["runs"]:
                if item.get("seq") == seq:
                    item["has_snapshot"] = True
                    break
            save_task(task_dir, fresh_state)

    return record


def cmd_run(args: argparse.Namespace) -> dict[str, object]:
    task_dir = Path(args.task).expanduser()
    stage = validate_token(args.stage, "stage")
    name = validate_token(args.name, "name") if args.name else None
    if args.all and args.id:
        raise DeliverError("Cannot combine --all with --id")
    if not args.all and not args.id:
        raise DeliverError("Provide --id NAME or --all")

    raw_argv = list(args.command or [])
    if raw_argv and raw_argv[0] == "--":
        raw_argv = raw_argv[1:]

    # Validate --task is outside target repo BEFORE task_lock() creates --task.
    if args.repo:
        validate_task_outside_repo(task_dir, Path(args.repo).expanduser())
    elif not (task_dir / "task.json").is_file():
        validate_task_outside_repo(task_dir, Path.cwd())

    with task_lock(task_dir):
        state = load_task(task_dir)
        checks_map = dict(state["checks"]) if isinstance(state.get("checks"), dict) else {}

    if args.all:
        if not checks_map:
            raise DeliverError("No checks registered in this task yet; run with --id first")
        if raw_argv or args.source or args.check:
            raise DeliverError("--all replays registered check definitions; omit --source, --check, and command")
        results = []
        for cid in sorted(checks_map):
            spec = checks_map[cid]
            repo_path = Path(args.repo).expanduser() if args.repo else Path(spec["repo"])
            rec = run_single_check(
                task_dir,
                check_id=cid,
                stage=stage,
                name=name,
                repo=repo_path,
                argv=list(spec["argv"]),
                sources=list(spec["sources"]),
                checks=list(spec["checks"]),
                covers=list(args.covers or spec.get("covers", [])),
                timeout=args.timeout if args.timeout is not None else float(spec.get("timeout", DEFAULT_TIMEOUT)),
                max_bytes=args.max_bytes,
                expected=args.expect,
                match_pattern=args.match,
                restore_after=args.restore_after,
                restore_from=args.restore_from,
            )
            results.append(rec)
        return {"task": str(task_dir.resolve()), "stage": stage, "runs": results}

    check_id = validate_token(args.id, "id")
    cached = checks_map.get(check_id, {})
    repo_path = (
        Path(args.repo).expanduser()
        if args.repo
        else Path(cached["repo"])
        if "repo" in cached
        else Path.cwd()
    )
    argv = raw_argv if raw_argv else list(cached.get("argv", []))
    if not argv:
        raise DeliverError(f"No command provided for check '{check_id}' (pass after '--')")
    sources = list(args.source) if args.source is not None else list(cached.get("sources", []))
    checks = list(args.check) if args.check is not None else list(cached.get("checks", []))
    covers = list(args.covers) if args.covers is not None else list(cached.get("covers", []))
    timeout = args.timeout if args.timeout is not None else float(cached.get("timeout", DEFAULT_TIMEOUT))

    return run_single_check(
        task_dir,
        check_id=check_id,
        stage=stage,
        name=name,
        repo=repo_path,
        argv=argv,
        sources=sources,
        checks=checks,
        covers=covers,
        timeout=timeout,
        max_bytes=args.max_bytes,
        expected=args.expect,
        match_pattern=args.match,
        restore_after=args.restore_after,
        restore_from=args.restore_from,
    )


def cmd_restore(args: argparse.Namespace) -> dict[str, object]:
    task_dir = Path(args.task).expanduser()
    check_id = validate_token(args.id, "id")
    stage_spec = args.stage
    if args.repo:
        validate_task_outside_repo(task_dir, Path(args.repo).expanduser())
    with task_lock(task_dir):
        state = load_task(task_dir)
        entry = find_latest_entry(state, check_id, stage_spec, require_snapshot=True)
        if entry is None:
            raise DeliverError(f"No snapshot found for check '{check_id}' stage '{stage_spec}'")
        rec = load_run_record(task_dir, entry)
        repo_path = Path(args.repo).expanduser() if args.repo else Path(str(rec["repo"]))
        validate_task_outside_repo(task_dir, repo_path)
        info = restore_snapshot(task_dir, str(rec["snapshot"]), repo_path)
        return {
            "task": str(task_dir.resolve()),
            "repo": str(repo_path.resolve()),
            "id": check_id,
            "stage": rec["stage"],
            "seq": rec["seq"],
            **info,
        }


def cmd_record(args: argparse.Namespace) -> dict[str, object]:
    task_dir = Path(args.task).expanduser()
    check_id = validate_token(args.id, "id")
    stage = validate_token(args.stage, "stage")
    status = args.status
    if status not in RECORD_STATUSES:
        raise DeliverError(f"Status must be one of: {', '.join(RECORD_STATUSES)}")
    if not args.reason.strip():
        raise DeliverError("--reason must be non-empty")
    covers = sorted({validate_token(c, "criterion") for c in (args.covers or [])})

    if args.repo:
        validate_task_outside_repo(task_dir, Path(args.repo).expanduser())

    with task_lock(task_dir):
        state = load_task(task_dir)
        seq = int(state["next_seq"])
        state["next_seq"] = seq + 1
        slug = f"{seq:04d}-{stage}-{check_id}"
        run_rel = f"runs/{slug}.json"
        record: dict[str, object] = {
            "seq": seq,
            "id": check_id,
            "stage": stage,
            "name": None,
            "kind": "record",
            "repo": str(Path(args.repo).expanduser().resolve()) if args.repo else None,
            "covers": covers,
            "recorded_at": now_iso(),
            "status": status,
            "reason": args.reason.strip(),
            "exit_code": None,
            "expected": None,
            "expected_met": None,
            "snapshot": None,
        }
        atomic_write_json(task_dir / run_rel, record)
        runs_list = state["runs"]
        assert isinstance(runs_list, list)
        runs_list.append(
            {
                "seq": seq,
                "id": check_id,
                "stage": stage,
                "name": None,
                "kind": "record",
                "file": run_rel,
                "has_snapshot": False,
            }
        )
        checks_map = state["checks"]
        assert isinstance(checks_map, dict)
        if check_id in checks_map and covers:
            checks_map[check_id]["covers"] = sorted(set(checks_map[check_id].get("covers", [])) | set(covers))
        save_task(task_dir, state)
        return record


def summarize_attempt(rec: dict[str, object]) -> dict[str, object]:
    return {
        "seq": rec["seq"],
        "stage": rec["stage"],
        "name": rec.get("name"),
        "kind": rec.get("kind", "exec"),
        "repo": rec.get("repo"),
        "git_head": rec.get("git_head"),
        "status": rec["status"],
        "exit_code": rec.get("exit_code"),
        "signal": rec.get("signal"),
        "duration_ms": rec.get("duration_ms"),
        "cpu_ms": rec.get("cpu_ms"),
        "peak_rss_kb": rec.get("peak_rss_kb"),
        "truncated": rec.get("truncated"),
        "expected": rec.get("expected"),
        "match_ok": rec.get("match_ok"),
        "expected_met": rec.get("expected_met"),
        "reason": rec.get("reason"),
        "log_path": rec.get("log_path"),
        "has_snapshot": bool(rec.get("snapshot")),
    }


def check_attempt_freshness(rec: dict[str, object], repo: Path) -> dict[str, object]:
    if not repo.is_dir():
        return {"verdict": "unknown", "reason": "repository directory no longer exists"}
    after = rec.get("after")
    if not isinstance(after, dict):
        return {"verdict": "unknown", "reason": "attempt has no post-run input digests"}
    src_recorded = after.get("sources", {})
    chk_recorded = after.get("checks", {})
    cur_sources = digest_files(repo, list(src_recorded), allow_missing=True, label="source")
    cur_checks = digest_files(repo, list(chk_recorded), allow_missing=True, label="check")
    drifted_sources = [k for k in sorted(src_recorded) if src_recorded.get(k) != cur_sources.get(k)]
    drifted_checks = [k for k in sorted(chk_recorded) if chk_recorded.get(k) != cur_checks.get(k)]
    if drifted_sources or drifted_checks:
        return {
            "verdict": "stale",
            "drifted_sources": drifted_sources,
            "drifted_checks": drifted_checks,
        }
    return {"verdict": "fresh", "drifted_sources": [], "drifted_checks": []}


def cmd_compare(args: argparse.Namespace) -> dict[str, object]:
    task_dir = Path(args.task).expanduser()
    check_id = validate_token(args.id, "id")
    state = load_task(task_dir)

    from_entry = find_latest_entry(state, check_id, args.from_stage)
    to_entry = find_latest_entry(state, check_id, args.to_stage)

    missing = []
    if from_entry is None:
        missing.append(args.from_stage)
    if to_entry is None:
        missing.append(args.to_stage)
    if missing:
        return {
            "id": check_id,
            "missing_stages": missing,
            "from": summarize_attempt(load_run_record(task_dir, from_entry)) if from_entry else None,
            "to": summarize_attempt(load_run_record(task_dir, to_entry)) if to_entry else None,
            "comparability": {"verdict": "missing_evidence"},
            "freshness": {"verdict": "unknown", "scope": "declared_inputs_only"},
        }

    assert from_entry is not None and to_entry is not None
    from_rec = load_run_record(task_dir, from_entry)
    to_rec = load_run_record(task_dir, to_entry)

    ordering_ok = int(to_rec["seq"]) > int(from_rec["seq"])
    ordering = {
        "ok": ordering_ok,
        "warning": (
            None
            if ordering_ok
            else f"to attempt (seq {to_rec['seq']}) predates from attempt (seq {from_rec['seq']}); rerun '{args.to_stage}' after '{args.from_stage}'"
        ),
    }

    if from_rec.get("kind") != "exec" or to_rec.get("kind") != "exec":
        comparability: dict[str, object] = {
            "verdict": "incomparable",
            "reason": "non-executed record cannot be mechanically compared with an execution",
        }
        freshness: dict[str, object] = {"verdict": "unknown", "scope": "declared_inputs_only"}
        leads = None
    else:
        argv_same = from_rec.get("argv") == to_rec.get("argv")
        f_before = from_rec["before"]
        t_before = to_rec["before"]
        assert isinstance(f_before, dict) and isinstance(t_before, dict)

        f_checks = f_before["checks"]
        t_checks = t_before["checks"]
        f_sources = f_before["sources"]
        t_sources = t_before["sources"]

        check_paths_same = set(f_checks) == set(t_checks)
        checks_same = f_checks == t_checks
        changed_checks = sorted(
            k for k in set(f_checks) | set(t_checks) if f_checks.get(k) != t_checks.get(k)
        )
        source_paths_same = set(f_sources) == set(t_sources)
        source_changed = f_sources != t_sources
        inputs_stable = bool(from_rec.get("inputs_stable")) and bool(to_rec.get("inputs_stable"))
        mutated_during_run = []
        if not from_rec.get("inputs_stable"):
            mutated_during_run.append(
                f"{from_rec['stage']} (seq {from_rec['seq']}): {', '.join(from_rec.get('mutated_during_run', [])) or 'incomplete'}"
            )
        if not to_rec.get("inputs_stable"):
            mutated_during_run.append(
                f"{to_rec['stage']} (seq {to_rec['seq']}): {', '.join(to_rec.get('mutated_during_run', [])) or 'incomplete'}"
            )

        if not inputs_stable:
            comp_verdict = "unstable"
        elif not (argv_same and check_paths_same and checks_same and source_paths_same):
            comp_verdict = "incomparable"
        else:
            comp_verdict = "comparable"

        same_repo = from_rec.get("repo") == to_rec.get("repo")
        comparability = {
            "verdict": comp_verdict,
            "argv_same": argv_same,
            "check_paths_same": check_paths_same,
            "checks_same": checks_same,
            "changed_checks": changed_checks,
            "source_paths_same": source_paths_same,
            "source_changed": source_changed,
            "same_repo": same_repo,
            "inputs_stable": inputs_stable,
            "mutated_during_run": mutated_during_run,
        }

        # Explicit cross-copy freshness rule.
        query_repo_str = (
            str(Path(args.repo).expanduser().resolve())
            if args.repo
            else str(to_rec.get("repo") or "")
        )
        from_matches = bool(query_repo_str) and from_rec.get("repo") == query_repo_str
        to_matches = bool(query_repo_str) and to_rec.get("repo") == query_repo_str

        if to_rec.get("restored_after") and from_matches:
            checked_label = "from"
            fresh_detail = check_attempt_freshness(from_rec, Path(query_repo_str))
            fresh_detail["note"] = "to attempt auto-restored --source after run; freshness checked against from"
        elif to_matches:
            checked_label = "to"
            fresh_detail = check_attempt_freshness(to_rec, Path(query_repo_str))
        elif from_matches:
            checked_label = "from"
            fresh_detail = check_attempt_freshness(from_rec, Path(query_repo_str))
        else:
            checked_label = None
            fresh_detail = {"verdict": "unknown", "reason": "neither attempt ran in supplied --repo"}

        freshness = {
            **fresh_detail,
            "checked_attempt": checked_label,
            "scope": "declared_inputs_only",
        }

        leads = None
        if from_rec.get("snapshot") and to_rec.get("snapshot"):
            leads = compute_snapshot_leads(
                task_dir,
                str(from_rec["snapshot"]),
                str(to_rec["snapshot"]),
                str(from_rec["stage"]),
                str(to_rec["stage"]),
                include_diff=not args.no_diff,
            )

    covers = sorted(set(from_rec.get("covers", [])) | set(to_rec.get("covers", [])))
    resource_delta: dict[str, object] | None = None
    if from_rec.get("kind") == "exec" and to_rec.get("kind") == "exec":
        def delta_or_none(key: str) -> int | None:
            a, b = from_rec.get(key), to_rec.get(key)
            return (int(b) - int(a)) if isinstance(a, int) and isinstance(b, int) else None

        resource_delta = {
            "duration_ms_delta": delta_or_none("duration_ms"),
            "cpu_ms_delta": delta_or_none("cpu_ms"),
            "peak_rss_kb_delta": delta_or_none("peak_rss_kb"),
            "note": "relative child-process lead only; includes runtime startup overhead",
        }

    out: dict[str, object] = {
        "id": check_id,
        "covers": covers,
        "from": summarize_attempt(from_rec),
        "to": summarize_attempt(to_rec),
        "ordering": ordering,
        "comparability": comparability,
        "freshness": freshness,
    }
    if resource_delta is not None:
        out["resource_delta"] = resource_delta
    if leads is not None:
        out["leads"] = leads
    return out


def cmd_status(args: argparse.Namespace) -> dict[str, object]:
    task_dir = Path(args.task).expanduser()
    state = load_task(task_dir)
    checks_map = state["checks"]
    runs_list = state["runs"]
    assert isinstance(checks_map, dict) and isinstance(runs_list, list)

    by_id: dict[str, dict[str, object]] = {}
    for cid, spec in sorted(checks_map.items()):
        by_id[cid] = {
            "id": cid,
            "repo": spec.get("repo"),
            "covers": list(spec.get("covers", [])),
            "sources": list(spec.get("sources", [])),
            "checks": list(spec.get("checks", [])),
            "argv": list(spec.get("argv", [])),
            "latest_by_stage": {},
            "probes": [],
        }

    for entry in runs_list:
        rec = load_run_record(task_dir, entry)
        cid = str(rec["id"])
        bucket = by_id.setdefault(
            cid,
            {
                "id": cid,
                "repo": rec.get("repo"),
                "covers": [],
                "sources": [],
                "checks": [],
                "argv": [],
                "latest_by_stage": {},
                "probes": [],
            },
        )
        bucket["covers"] = sorted(set(bucket["covers"]) | set(rec.get("covers", [])))
        summary = summarize_attempt(rec)
        if rec["stage"] == "probe":
            bucket["probes"].append(summary)
        else:
            stage_key = str(rec["stage"])
            bucket["latest_by_stage"][stage_key] = summary
            if rec.get("name"):
                bucket["latest_by_stage"][f"{stage_key}:{rec['name']}"] = summary

    criteria: dict[str, list[str]] = {}
    for cid, info in by_id.items():
        for crit in info["covers"]:
            criteria.setdefault(crit, []).append(cid)

    return {
        "task": str(task_dir.resolve()),
        "total_runs": len(runs_list),
        "criteria": {k: sorted(v) for k, v in sorted(criteria.items())},
        "checks": [by_id[k] for k in sorted(by_id)],
    }


def cmd_rank(args: argparse.Namespace) -> dict[str, object]:
    """Mechanically filter and summarize named swarm candidates for (blind) judging."""
    task_dir = Path(args.task).expanduser()
    check_id = validate_token(args.id, "id")
    stage = validate_token(args.stage, "stage")
    baseline_spec = args.baseline
    state = load_task(task_dir)

    baseline_entry = find_latest_entry(state, check_id, baseline_spec) if baseline_spec else None
    baseline_rec = load_run_record(task_dir, baseline_entry) if baseline_entry else None

    runs_list = state["runs"]
    assert isinstance(runs_list, list)
    latest_by_name: dict[str, dict[str, object]] = {}
    for entry in runs_list:
        if entry.get("id") != check_id or entry.get("stage") != stage:
            continue
        if entry.get("kind") != "exec":
            continue
        wname = entry.get("name")
        if not wname:
            continue
        latest_by_name[str(wname)] = entry

    if not latest_by_name:
        raise DeliverError(f"No named runs found for check '{check_id}' stage '{stage}'")

    raw_rows: list[tuple[str, str, dict[str, object]]] = []
    for wname, entry in latest_by_name.items():
        rec = load_run_record(task_dir, entry)
        # Deterministic blind sort key based on content hash + seq (hides worker naming order).
        src_digest_blob = json.dumps(rec.get("before", {}).get("sources", {}), sort_keys=True).encode("utf-8")
        sort_hash = hashlib.sha256(src_digest_blob + f":{rec['seq']}".encode("utf-8")).hexdigest()
        raw_rows.append((sort_hash, wname, rec))

    if args.blind:
        raw_rows.sort(key=lambda item: item[0])
    else:
        raw_rows.sort(key=lambda item: item[1])

    blind_map: dict[str, dict[str, object]] = {}
    evaluated: list[dict[str, object]] = []
    blind_diffs_dir: Path | None = None
    wrote_blind_diffs = False
    if args.blind:
        blind_diffs_dir = task_dir / "blind-diffs" / check_id
        if blind_diffs_dir.is_dir():
            for stale in blind_diffs_dir.glob("C*.diff"):
                stale.unlink(missing_ok=True)

    for idx, (_, wname, rec) in enumerate(raw_rows, start=1):
        label = f"C{idx}" if args.blind else wname
        stage_ref = f"{stage}:{wname}"
        blind_map[label] = {
            "name": wname,
            "stage_ref": stage_ref,
            "seq": rec["seq"],
            "repo": rec.get("repo"),
            "snapshot": rec.get("snapshot"),
        }

        disqualifiers: list[str] = []
        if rec.get("status") != "completed":
            disqualifiers.append(f"status={rec.get('status')}")
        elif rec.get("exit_code") != 0:
            disqualifiers.append(f"exit_code={rec.get('exit_code')}")
        if not rec.get("inputs_stable"):
            disqualifiers.append("unstable_inputs")

        resource_delta: dict[str, object] | None = None
        leads: dict[str, object] | None = None

        if baseline_rec is not None and baseline_rec.get("kind") == "exec":
            if int(rec["seq"]) <= int(baseline_rec["seq"]):
                disqualifiers.append(f"predates_baseline(seq {rec['seq']} <= {baseline_rec['seq']})")
            if rec.get("argv") != baseline_rec.get("argv"):
                disqualifiers.append("argv_changed")
            b_before = baseline_rec["before"]
            c_before = rec["before"]
            assert isinstance(b_before, dict) and isinstance(c_before, dict)
            if set(b_before["checks"]) != set(c_before["checks"]) or b_before["checks"] != c_before["checks"]:
                changed = sorted(
                    k
                    for k in set(b_before["checks"]) | set(c_before["checks"])
                    if b_before["checks"].get(k) != c_before["checks"].get(k)
                )
                disqualifiers.append("check_modified:" + ",".join(changed))
            if set(b_before["sources"]) != set(c_before["sources"]):
                disqualifiers.append("source_scope_changed")
            elif b_before["sources"] == c_before["sources"]:
                disqualifiers.append("source_unchanged")

            def delta_key(key: str) -> int | None:
                a, b = baseline_rec.get(key), rec.get(key)
                return (int(b) - int(a)) if isinstance(a, int) and isinstance(b, int) else None

            resource_delta = {
                "duration_ms_delta": delta_key("duration_ms"),
                "cpu_ms_delta": delta_key("cpu_ms"),
                "peak_rss_kb_delta": delta_key("peak_rss_kb"),
            }
            if baseline_rec.get("snapshot") and rec.get("snapshot"):
                diff_out = (blind_diffs_dir / f"{label}.diff") if blind_diffs_dir is not None else None
                leads = compute_snapshot_leads(
                    task_dir,
                    str(baseline_rec["snapshot"]),
                    str(rec["snapshot"]),
                    str(baseline_rec["stage"]),
                    label,
                    include_diff=not args.no_diff,
                    diff_out_path=diff_out,
                )
                if diff_out is not None and leads is not None:
                    wrote_blind_diffs = True

        row: dict[str, object] = {
            "label": label,
            "eligible": len(disqualifiers) == 0,
            "disqualifiers": disqualifiers,
            "status": rec.get("status"),
            "exit_code": rec.get("exit_code"),
            "duration_ms": rec.get("duration_ms"),
            "cpu_ms": rec.get("cpu_ms"),
            "peak_rss_kb": rec.get("peak_rss_kb"),
            "has_snapshot": bool(rec.get("snapshot")),
        }
        if not args.blind:
            row["name"] = wname
            row["stage_ref"] = stage_ref
            row["seq"] = rec["seq"]
            row["repo"] = rec.get("repo")
            row["log_path"] = rec.get("log_path")
        if resource_delta is not None:
            row["resource_delta_vs_baseline"] = resource_delta
        if leads is not None:
            row["leads_vs_baseline"] = leads
        evaluated.append(row)

    # Sort mechanically: eligible first, then lower peak RSS / CPU / net lines for quick scanning.
    def rank_key(item: dict[str, object]) -> tuple:
        leads_obj = item.get("leads_vs_baseline") or {}
        assert isinstance(leads_obj, dict)
        return (
            0 if item["eligible"] else 1,
            item["peak_rss_kb"] if isinstance(item["peak_rss_kb"], int) else 10**12,
            item["cpu_ms"] if isinstance(item["cpu_ms"], int) else 10**12,
            leads_obj.get("net_lines", 10**9),
            str(item["label"]),
        )

    evaluated.sort(key=rank_key)

    result: dict[str, object] = {
        "id": check_id,
        "stage": stage,
        "baseline": baseline_spec if baseline_rec is not None else None,
        "blind": bool(args.blind),
        "eligible_count": sum(1 for r in evaluated if r["eligible"]),
        "total_candidates": len(evaluated),
        "candidates": evaluated,
    }
    if args.blind:
        map_path = task_dir / f"blind-map-{check_id}.json"
        atomic_write_json(map_path, blind_map)
        result["blind_map_path"] = str(map_path)
        if wrote_blind_diffs and blind_diffs_dir is not None:
            result["blind_diffs_dir"] = str(blind_diffs_dir)
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="subcommand", required=True)

    run_p = sub.add_parser("run", help="execute an approved check and record digests/logs")
    run_p.add_argument("--task", required=True, help="private task directory outside --repo")
    run_p.add_argument("--repo", help="target repository root (defaults to cached repo or cwd)")
    run_p.add_argument("--id", help="stable check identifier")
    run_p.add_argument("--all", action="store_true", help="replay every registered check in --task")
    run_p.add_argument("--stage", required=True, help="stage label (baseline, candidate, probe, refined, ...)")
    run_p.add_argument("--name", help="optional probe/experiment label")
    run_p.add_argument("--source", action="append", default=None, help="repo-relative product file (repeatable)")
    run_p.add_argument("--check", action="append", default=None, help="repo-relative test/check file (repeatable)")
    run_p.add_argument("--covers", action="append", default=None, help="criterion ID covered (repeatable)")
    run_p.add_argument("--expect", choices=("pass", "fail"), help="optional expected outcome")
    run_p.add_argument("--match", help="optional regex expected in captured output")
    run_p.add_argument("--timeout", type=float, default=None, help="timeout in seconds (default 60)")
    run_p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_CAPTURE_BYTES, help="max log bytes retained")
    run_p.add_argument("--restore-after", action="store_true", help="restore --source from snapshot after run")
    run_p.add_argument("--restore-from", default="candidate", help="snapshot stage for --restore-after (default candidate)")
    run_p.add_argument("command", nargs=argparse.REMAINDER, help="command argv after '--'")

    cmp_p = sub.add_parser("compare", help="compare two stages for a check")
    cmp_p.add_argument("--task", required=True, help="private task directory")
    cmp_p.add_argument("--repo", help="repository root to check disk freshness against")
    cmp_p.add_argument("--id", required=True, help="check identifier")
    cmp_p.add_argument("--from", dest="from_stage", required=True, help="source stage (or stage:name)")
    cmp_p.add_argument("--to", dest="to_stage", required=True, help="target stage (or stage:name)")
    cmp_p.add_argument("--no-diff", action="store_true", help="omit inline unified_diff from JSON output")

    res_p = sub.add_parser("restore", help="restore snapshotted --source files without touching Git")
    res_p.add_argument("--task", required=True, help="private task directory")
    res_p.add_argument("--repo", help="target repository root (defaults to snapshot repo)")
    res_p.add_argument("--id", required=True, help="check identifier")
    res_p.add_argument("--stage", default="candidate", help="snapshot stage to restore (default candidate)")

    rec_p = sub.add_parser("record", help="record a skipped or inconclusive check explicitly")
    rec_p.add_argument("--task", required=True, help="private task directory")
    rec_p.add_argument("--repo", help="optional repository root")
    rec_p.add_argument("--id", required=True, help="check identifier")
    rec_p.add_argument("--stage", required=True, help="stage label")
    rec_p.add_argument("--status", required=True, choices=RECORD_STATUSES)
    rec_p.add_argument("--reason", required=True, help="why the check is skipped or inconclusive")
    rec_p.add_argument("--covers", action="append", default=None, help="criterion ID covered (repeatable)")

    st_p = sub.add_parser("status", help="summarize recorded checks, stages, probes, and criteria")
    st_p.add_argument("--task", required=True, help="private task directory")

    rk_p = sub.add_parser("rank", help="filter and compare named swarm candidates for (blind) judging")
    rk_p.add_argument("--task", required=True, help="private task directory")
    rk_p.add_argument("--id", required=True, help="check identifier")
    rk_p.add_argument("--stage", default="candidate", help="candidate stage label (default candidate)")
    rk_p.add_argument("--baseline", default="baseline", help="baseline stage to verify check immutability against")
    rk_p.add_argument("--blind", action="store_true", help="anonymize candidate labels (C1..CN), write blind-map JSON and full blind-diffs/")
    rk_p.add_argument("--no-diff", action="store_true", help="omit inline unified_diff from JSON output (full blind-diffs/ files are still written with --blind)")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handlers = {
        "run": cmd_run,
        "compare": cmd_compare,
        "restore": cmd_restore,
        "record": cmd_record,
        "status": cmd_status,
        "rank": cmd_rank,
    }
    try:
        output = handlers[args.subcommand](args)
    except DeliverError as err:
        print(json.dumps({"error": str(err)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(output, indent=2, ensure_ascii=False))
    if isinstance(output, dict) and output.get("status") == "interrupted":
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
