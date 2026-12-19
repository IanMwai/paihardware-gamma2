"""`pai` command-line entry point.

Two layers over the same underlying workflows:

* Direct subcommands for the **developer** persona (scriptable, no prompts)::

      pai hardware [--simulate] [--test] [-- CMD...]  # start acquisition (headless by default)
      pai stop <run|latest>               # ask a running acquisition to stop cleanly
      pai dashboard <run|latest>          # dashboard on a run (or the newest)
      pai archive push|copy|verify|status|cleanup|mark-archived <run>
      pai archive push-ready              # push every run waiting to be archived
      pai runs list [--all|--state S|--since D|--match T]  # short view by default
      pai runs summary | clean [--yes] | promote|demote|delete <run>
      pai status                          # who is measuring, campaign reservations, archive health
      pai dataset index <runs-folder>     # index.csv / partial.csv / excluded.csv from manifests
      pai fetch <run>                     # retry pulling NVML files from gamma

* An interactive **menu** for the lab-demo persona, shown when `pai` is run with
  no arguments. It favors fast uptime and quick live/replay viewing.

Where the DAQ is attached to another machine (gamma2: a Windows VM on the
host, see `vm.py`), `pai hardware` starts the run there over SSH and this side
serves the dashboard, stops the run and archives it. Same commands, same menu.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

# Auto-generated run names look like "GPU Run 0", "GPU Run 1", ... (test runs
# count their own "Test Run N" sequence). The run folder appends a
# _<timestamp>, e.g. "GPU Run 0_20260624_132551".
_AUTO_NAME_PREFIX = "GPU Run"
_TEST_NAME_PREFIX = "Test Run"


def _auto_name_re(prefix: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(prefix)} (\d+)(?:_\d{{8}}_\d{{6}})?(?:_\d+)?$")


def _repo_root() -> Path:
    # cli.py lives in <root>/gpu_power_monitor/, so the repo root is one up.
    return Path(__file__).resolve().parent.parent


def _default_config() -> Path:
    """configs/default.yaml, unless PAI_CONFIG (env or .env) names another one.

    A machine whose wiring differs from gamma2's (theta) sets e.g.
    PAI_CONFIG=theta.yaml in the host's .env, so the menu and every command
    use its channel map; in VM mode the name is passed on to the VM's clone.
    """
    from gpu_power_monitor.config import load_dotenv

    load_dotenv()
    name = os.environ.get("PAI_CONFIG", "").strip()
    if not name:
        return _repo_root() / "configs" / "default.yaml"
    path = Path(name).expanduser()
    if path.is_absolute():
        return path
    for candidate in (_repo_root() / "configs" / path, _repo_root() / path):
        if candidate.is_file():
            return candidate
    return _repo_root() / "configs" / path


def _default_port() -> int:
    """Dashboard port: PAI_DASHBOARD_PORT (env or .env), else 8000."""
    from gpu_power_monitor.config import load_dotenv

    load_dotenv()
    value = os.environ.get("PAI_DASHBOARD_PORT", "").strip()
    return int(value) if value else 8000


def _output_root() -> Path:
    """Where runs live: ``storage.output_root`` from the config.

    ``PAI_OUTPUT_ROOT`` in ``.env`` overrides it (on the gamma2 VM that is the
    share served by gamma2), and a relative value means "inside the project
    folder". Every listing/lookup goes through here so `pai runs`, `pai
    archive`, `pai fetch` and auto-naming all see the same folder acquisition
    writes to.
    """
    from gpu_power_monitor.config import load_config

    try:
        return Path(load_config(_default_config()).storage.output_root)
    except Exception:  # unreadable config: fall back to the historical default
        return _repo_root() / "output"


def _state_dir() -> Path:
    """Machine-wide state (active run, campaign reservation, archive health)."""
    from gpu_power_monitor.activity import state_dir

    return state_dir(_output_root())


def _list_runs() -> list[Path]:
    """Run directories under output/ (archive-bound) and output/test/, newest first."""
    from gpu_power_monitor.utils import TEST_RUNS_SUBDIR

    root = _output_root()
    if not root.exists():
        return []
    # Dot-folders are tooling state (the gamma2 host keeps VM launch logs under
    # output/.pai), never runs.
    runs = [
        p for p in root.iterdir()
        if p.is_dir() and p.name != TEST_RUNS_SUBDIR and not p.name.startswith(".")
    ]
    test_root = root / TEST_RUNS_SUBDIR
    if test_root.is_dir():
        runs += [p for p in test_root.iterdir() if p.is_dir() and not p.name.startswith(".")]
    from gpu_power_monitor.runs_view import sort_runs

    # Newest *start* first (from the run id): sorting by modification time made
    # every archive status update move an old run to the top.
    return sort_runs(runs)


def _latest_run() -> Path | None:
    runs = _list_runs()
    return runs[0] if runs else None


def _resolve_run(run: str | Path) -> Path:
    """Resolve a run reference to a directory, accepting a bare run name.

    A user-typed name like ``GPU Run 0_20260624_132551`` is resolved against
    ``output/`` (and ``output/test/``) so replay works regardless of the
    current directory.
    """
    from gpu_power_monitor.utils import TEST_RUNS_SUBDIR

    if str(run).strip().lower() == "latest":
        latest = _latest_run()
        if latest is not None:
            return latest
    path = Path(run)
    if path.is_dir():
        return path
    for candidate in (_output_root() / path.name, _output_root() / TEST_RUNS_SUBDIR / path.name):
        if candidate.is_dir():
            return candidate
    if any(ch in path.name for ch in "*?["):
        # A shell glob that matched nothing in the cwd (runs live under
        # output/, not the repo) arrives literally; honour it if it names
        # exactly one run.
        matches = sorted(
            d for root in (_output_root(), _output_root() / TEST_RUNS_SUBDIR)
            for d in root.glob(path.name) if d.is_dir()
        )
        if len(matches) == 1:
            return matches[0]
        if matches:
            print(f"[ERROR] '{path.name}' matches {len(matches)} runs: "
                  + ", ".join(m.name for m in matches))
    return path


def auto_run_name(*, test: bool = False) -> str:
    """Next ``GPU Run N`` (or ``Test Run N``) name, counting up from existing runs."""
    prefix = _TEST_NAME_PREFIX if test else _AUTO_NAME_PREFIX
    pattern = _auto_name_re(prefix)
    highest = -1
    for run in _list_runs():
        match = pattern.match(run.name)
        if match:
            highest = max(highest, int(match.group(1)))
    return f"{prefix} {highest + 1}"


# --------------------------------------------------------------------------- #
# Action handlers
# --------------------------------------------------------------------------- #
def run_dashboard(
    run_dir: Path,
    *,
    replay: bool = False,
    fullscreen: bool = False,
    port: int | None = None,
    open_browser: bool = True,
    config_path: Path | None = None,
    host: str | None = None,
) -> int:
    from gpu_power_monitor.config import load_config
    from gpu_power_monitor.web import serve

    port = port or _default_port()
    run_dir = _resolve_run(run_dir)
    if not run_dir.is_dir():
        print(f"[ERROR] No such run: {run_dir}")
        return 1
    config = load_config(config_path or _default_config())
    host = host or config.display.host
    if config.vm.enabled:
        open_browser = False  # the host is headless; people open the printed URL
    display = {
        "window_sec": config.display.window_sec,
        "refresh_ms": config.display.refresh_ms,
        "stale_after_sec": config.display.stale_after_sec,
        "y_limits": config.display.y_limits,
        "fullscreen": fullscreen or config.display.fullscreen,
        "replay": replay,
    }
    serve(run_dir, display=display, host=host, port=port, open_browser=open_browser)
    return 0


def run_archive(command: str, run_dir: Path, **kwargs) -> int:
    import json

    from gpu_power_monitor.archive import (
        archive_destination,
        archive_status,
        cleanup_local,
        copy_run,
        mark_archived,
        verify_archive,
    )
    from gpu_power_monitor.config import load_config

    run_dir = _resolve_run(run_dir)
    if not run_dir.is_dir():
        print(f"[ERROR] No such run: {run_dir}  (try: pai runs list)")
        return 1
    config = load_config(kwargs.get("config_path") or _default_config())
    archive_root = Path(kwargs.get("archive_root") or config.storage.archive_root)
    if command == "copy":
        dest = copy_run(run_dir, archive_root)
        print(f"[INFO] Archived and verified: {dest}")
    elif command == "push":
        from gpu_power_monitor.globus_push import GlobusUnavailable, push_run

        try:
            task_id = push_run(run_dir, config.storage.globus, archive_root)
        except (GlobusUnavailable, RuntimeError) as exc:
            print(f"[ERROR] {exc}")
            return 1
        print(f"[INFO] Transfer submitted (Globus task {task_id}).")
        print("[INFO] Globus queues and retries while the cluster is down; "
              "check with `pai archive status` or menu option 5.")
    elif command == "verify":
        verify_archive(run_dir, kwargs.get("archived_run_dir"))
        print("[INFO] Archive verification passed.")
    elif command == "status":
        data = archive_status(run_dir)
        if data.get("archive_status") == "transfer_pending":
            try:
                from gpu_power_monitor.globus_push import check_task

                check_task(run_dir)
                data = archive_status(run_dir)
            except Exception as exc:  # stale status is still useful
                print(f"[WARN] Could not refresh the Globus task: {exc}")
        print(json.dumps(data, indent=2, sort_keys=True))
        archive = data.get("archive", {})
        if data.get("archive_status") == "transfer_pending" and archive.get("last_hint"):
            print(f"[INFO] Transfer is waiting: {archive['last_hint']}")
        elif data.get("archive_status") == "push_failed":
            error = archive.get("last_error") or "see the manifest for details"
            print(f"[WARN] Push failed: {error}")
            print(f'[INFO] Retry with: pai archive push "{run_dir}"')
    elif command == "mark-archived":
        destination = kwargs.get("destination") or archive_destination(run_dir, archive_root)
        dest = mark_archived(run_dir, destination)
        print(f"[INFO] Marked archived: {dest}")
    elif command == "cleanup":
        delete = kwargs.get("delete", False)
        eligible = cleanup_local(run_dir, config.storage.retention_days, dry_run=not delete)
        if eligible and delete:
            print("[INFO] Local run deleted.")
        elif eligible:
            print("[INFO] Local run is cleanup-eligible. Re-run with --delete to remove it.")
        else:
            print("[INFO] Local run is not cleanup-eligible.")
    return 0


def run_push_ready(*, config_path: Path | None = None) -> int:
    """`pai archive push-ready` - submit every run that is waiting to be archived.

    Meant for an unattended sweep (the gamma2 archive timer): runs whose
    manifest says ``ready_to_archive`` or ``push_failed`` are pushed, everything
    else is left alone. Exit code is non-zero only if a push was attempted and
    failed, so a quiet sweep with nothing to do is a success.
    """
    from gpu_power_monitor import globus_push
    from gpu_power_monitor.config import load_config
    from gpu_power_monitor.manifest import load_manifest

    from gpu_power_monitor.activity import record_archive_health
    from gpu_power_monitor.runs_view import triage_errored

    config = load_config(config_path or _default_config())
    gcfg = config.storage.globus
    waiting = []
    pending = []
    for run in _list_runs():
        # Errored runs that recorded a useful amount become partial runs and
        # are archived like the rest; near-empty ones wait for `pai runs clean`.
        if triage_errored(run) == "partial":
            print(f"[INFO] {run.name}: errored after recording data - kept as a partial run and queued for archiving.")
        try:
            data = load_manifest(run)
        except (FileNotFoundError, ValueError, OSError):
            continue
        kind = data.get("run_kind", "archive")
        if kind == "test":
            continue
        if data.get("archive_status") == "transfer_pending":
            pending.append(run)
        if data.get("status") != "completed" and kind != "partial":
            continue
        if data.get("archive_status") in ("ready_to_archive", "push_failed"):
            waiting.append(run)
    if not waiting and not pending:
        print("[INFO] No runs waiting to be archived.")
        return 0
    reason = globus_push.globus_unready_reason(gcfg)
    if reason:
        print(f"[ERROR] Cannot push: {reason}")
        record_archive_health(_state_dir(), ok=False, reason=reason)
        return 1
    failures = 0
    globus_problem = None
    worked = False
    for run in waiting:
        try:
            task_id = globus_push.push_run(run, gcfg, config.storage.archive_root)
        except globus_push.GlobusUnavailable as exc:
            failures += 1
            globus_problem = globus_problem or str(exc)
            print(f"[WARN] {run.name}: push failed: {exc}")
            if exc.kind in ("session", "consent", "login", "network"):
                remaining = len(waiting) - waiting.index(run) - 1
                if remaining:
                    print(f"[WARN] Skipping the other {remaining} run(s) until that is fixed.")
                break
            continue
        except Exception as exc:
            failures += 1
            print(f"[WARN] {run.name}: push failed: {exc}")
            continue
        worked = True
        print(f"[INFO] {run.name}: transfer submitted (Globus task {task_id}).")
    # Keep transfer states current, so `pai runs list` shows archived runs
    # without anyone opening the menu.
    if globus_problem is None:
        for run in pending:
            try:
                status = globus_push.check_task(run)
            except globus_push.GlobusUnavailable as exc:
                globus_problem = str(exc)
                break
            except Exception:
                continue
            worked = True
            if status == "archived_verified":
                print(f"[INFO] {run.name}: archived and verified.")
            elif status == "push_failed":
                print(f"[WARN] {run.name}: transfer FAILED - it will be retried on the next sweep.")
    if globus_problem:
        record_archive_health(_state_dir(), ok=False, reason=globus_problem)
        return 1
    if worked:
        record_archive_health(_state_dir(), ok=True)
    return 1 if failures else 0


def run_stop(run: str | Path, timeout_sec: float = 75.0) -> int:
    """Request stop and wait for evidence, never promise unconfirmed cleanup."""
    from gpu_power_monitor.config import load_config
    from gpu_power_monitor.manifest import load_manifest
    from gpu_power_monitor.supervisor import TERMINAL
    from gpu_power_monitor.utils import request_stop
    from gpu_power_monitor import vm
    run_dir = _resolve_run(run)
    if not run_dir.is_dir():
        print(f"[ERROR] No such run: {run}")
        return 1
    cfg = load_config(_default_config())
    deadline = time.monotonic() + timeout_sec
    if cfg.vm.enabled:
        try:
            state = vm.control(cfg.vm, run_dir.name, "stop")
            while time.monotonic() < deadline:
                phase = state.get("state")
                if phase in TERMINAL:
                    if not state.get("worker_stopped"):
                        print(f"[ERROR] VM reports {state.get('reason')}; acquisition stop is unconfirmed.")
                        return 1
                    if phase == "completed" and state.get("storage_status") == "verified":
                        print("[INFO] Stopped and finalized (completed).")
                        return 0
                    print(f"[WARN] Stopped with incomplete data ({phase}; {state.get('reason')}).")
                    return 1
                if phase == "unknown":
                    break
                if state.get("worker_stopped"):
                    print("[WARN] Acquisition stopped with incomplete data; export/finalization still pending.")
                    return 1
                time.sleep(1)
                state = vm.control(cfg.vm, run_dir.name, "status")
        except vm.VmUnavailable as exc:
            print(f"[WARN] {exc}")
        print("[WARN] VM stop unconfirmed; trying shared STOP marker (legacy fallback).")
    request_stop(run_dir)
    while time.monotonic() < deadline:
        try:
            status = load_manifest(run_dir).get("status")
            if status in TERMINAL:
                print(f"[INFO] Run finalized ({status}).")
                return 0 if status == "completed" else 1
        except (OSError, ValueError):
            pass
        time.sleep(.5)
    print("[ERROR] Stop timed out; VM process exit is unconfirmed. Do not start another run.")
    return 1


def run_fetch(run: str | Path, *, config_path: Path | None = None) -> int:
    """`pai fetch <run>` - pull (or re-pull) the run's NVML files from gamma.

    The normal path fetches automatically when a run ends; this is the retry
    for runs that completed while gamma was unreachable.
    """
    from gpu_power_monitor.config import load_config
    from gpu_power_monitor.manifest import load_manifest, refresh_file_inventory, update_manifest
    from gpu_power_monitor.remote import NvmlLogger, remote_unready_reason

    run_dir = _resolve_run(run)
    if not run_dir.is_dir():
        print(f"[ERROR] No such run: {run}")
        return 1
    config = load_config(config_path or _default_config())
    reason = remote_unready_reason(config.remote)
    if reason:
        print(f"[ERROR] Cannot reach gamma: {reason}")
        return 1
    logger = NvmlLogger(config.remote, run_dir.name)
    print(f"[INFO] Fetching {logger.remote_dir} from {config.remote.host} ...")
    result = logger.stop_and_fetch(run_dir / "nvml")
    update_manifest(run_dir, nvml=result)
    if result.get("status") != "fetched":
        print(f"[ERROR] Fetch failed: {result.get('error')}")
        return 1
    print(f"[INFO] Fetched: {', '.join(result['files'])}")
    data = load_manifest(run_dir)
    if data.get("status") == "completed":
        refresh_file_inventory(run_dir)
        print("[INFO] Manifest file inventory refreshed (NVML files are now checksummed).")
    if data.get("archive_status") in ("archived_verified", "cleanup_eligible"):
        print("[WARN] This run was already archived WITHOUT the NVML files - push again to "
              f'complete the archive copy: pai archive push "{run_dir.name}"')
    return 0


def _relocate_run(run_dir: Path, *, test: bool) -> Path:
    """Move a run folder to match its kind (output/ vs output/test/).

    The manifest's ``run_kind`` is the source of truth; this move is only the
    browsable convenience, so every failure degrades to a warning and the run
    stays where it is (listings find it either way). Returns the current path.
    """
    import shutil

    from gpu_power_monitor.live_buffer import read_live_status
    from gpu_power_monitor.utils import runs_root

    dest_parent = runs_root(_output_root(), test=test)
    if run_dir.parent.resolve() == dest_parent.resolve():
        return run_dir
    if read_live_status(run_dir, stale_after_sec=5.0).state == "LIVE":
        print("[WARN] Run appears to be in use (acquisition/dashboard) - leaving the folder "
              "where it is; it is still listed correctly.")
        return run_dir
    dest = dest_parent / run_dir.name
    if dest.exists():
        print(f"[WARN] Not moving the folder, destination already exists: {dest}")
        return run_dir
    dest_parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.move(str(run_dir), str(dest))
    except OSError as exc:
        print(f"[WARN] Could not move the run folder ({exc}) - the run is still marked "
              f"correctly and stays at: {run_dir}")
        return run_dir
    print(f"[INFO] Moved to: {dest}")
    return dest


def _run_entries() -> list:
    from gpu_power_monitor.archive import run_kind
    from gpu_power_monitor.manifest import load_manifest
    from gpu_power_monitor.runs_view import Entry, run_started
    from gpu_power_monitor.utils import runs_root

    entries = []
    for r in _list_runs():
        note = ""
        try:
            kind = run_kind(load_manifest(r))
        except (FileNotFoundError, ValueError, OSError):
            kind = None
        if kind in ("test", "archive"):
            is_test = kind == "test"
            if r.parent.resolve() != runs_root(_output_root(), test=is_test).resolve():
                fix = "demote" if is_test else "promote"
                note = f'   <- folder mismatch, fix with: pai runs {fix} "{r.name}"'
        entries.append(Entry(r, _archive_label(r), run_started(r), note))
    return entries


def run_runs(action: str, run: str | None, *, show_all: bool = False, state: str | None = None,
             since: str | None = None, match: str | None = None, limit: int = 15, parts: int = 3,
             yes: bool = False, older_than: float | None = None, tests: bool = False,
             errored: bool = False, all_runs: bool = False) -> int:
    """`pai runs` - list local runs, or manage the test-vs-archive split."""
    import datetime as dt

    from gpu_power_monitor.activity import archive_problem
    from gpu_power_monitor.archive import delete_test_run, set_run_kind
    from gpu_power_monitor.runs_view import filter_entries, render_list, render_summary

    if action in ("list", "summary"):
        problem = archive_problem(_state_dir())
        if problem:
            print(f"[WARN] {problem}")
            print()
        entries = _run_entries()
        if not entries:
            print("[INFO] No runs found under output/.")
            return 0
        if action == "summary":
            for line in render_summary(entries, parts):
                print(line)
            return 0
        since_dt = None
        if since:
            try:
                since_dt = dt.datetime.fromisoformat(since)
            except ValueError:
                print(f"[ERROR] --since wants a date like 2026-11-13, got {since!r}")
                return 2
        filtered = bool(state or since or match)
        chosen = filter_entries(entries, state=state, since=since_dt, match=match)
        for line in render_list(chosen, show_all=show_all, limit=limit, filtered=filtered):
            print(line)
        return 0
    if action == "clean":
        return _runs_clean(yes=yes, older_than=older_than, tests=tests, errored=errored)
    if action == "prune-spool" and all_runs:
        return _prune_all_spools()
    if not run:
        print(f"[ERROR] 'pai runs {action}' needs a run name.")
        return 1
    run_dir = _resolve_run(run)
    if not run_dir.is_dir():
        print(f"[ERROR] No such run: {run}")
        return 1
    try:
        if action == "prune-spool":
            from gpu_power_monitor import vm
            from gpu_power_monitor.config import load_config
            cfg = load_config(_default_config())
            if not cfg.vm.enabled:
                raise RuntimeError("Spool reclamation requires VM process verification")
            # Pruning re-hashes every chunk on both sides before deleting
            # anything; for an hour-long run that takes minutes, not seconds.
            state = vm.control(cfg.vm, run_dir.name, "prune-spool", timeout=PRUNE_TIMEOUT_SEC)
            print(f"[INFO] Spool reclamation: {state}")
            return 0 if state.get("state") == "pruned" else 1
        if action == "recover":
            from gpu_power_monitor import vm
            from gpu_power_monitor.config import load_config
            cfg = load_config(_default_config())
            if not cfg.vm.enabled:
                print("[ERROR] Recovery requires VM process verification.")
                return 1
            try:
                state = vm.control(cfg.vm, run_dir.name, "recover")
            except vm.VmUnavailable as exc:
                print(f"[ERROR] Recovery unconfirmed: {exc}")
                return 1
            print(f"[INFO] Recovery result: {state}")
            return 0 if state.get("state") == "interrupted" else 1
        if action == "promote":
            set_run_kind(run_dir, "archive")
            run_dir = _relocate_run(run_dir, test=False)
            print(f"[INFO] '{run_dir.name}' is now archive-bound.")
            print(f'[INFO] Push it with: pai archive push "{run_dir.name}"  (or menu option 5)')
        elif action == "demote":
            set_run_kind(run_dir, "test")
            run_dir = _relocate_run(run_dir, test=True)
            print(f"[INFO] '{run_dir.name}' is now a test run - it stays local and is never archived.")
        elif action == "delete":
            delete_test_run(run_dir)
            print(f"[INFO] Deleted test run: {run_dir.name}")
    except (RuntimeError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}")
        return 1
    return 0


PRUNE_TIMEOUT_SEC = 1800.0


def _prune_all_spools() -> int:
    """`pai runs prune-spool --all` - reclaim the VM spool of every verified run."""
    from gpu_power_monitor import vm
    from gpu_power_monitor.config import load_config
    from gpu_power_monitor.manifest import load_manifest

    cfg = load_config(_default_config())
    if not cfg.vm.enabled:
        print("[ERROR] Spool reclamation only applies where the DAQ is in a VM (gamma2).")
        return 1
    pruned = skipped = failed = 0
    for run in _list_runs():
        try:
            data = load_manifest(run)
        except (OSError, ValueError):
            continue
        if data.get("archive_status") != "archived_verified":
            continue
        if not data.get("supervision"):
            skipped += 1  # recorded before supervised spooling: nothing to reclaim
            continue
        try:
            state = vm.control(cfg.vm, run.name, "prune-spool", timeout=PRUNE_TIMEOUT_SEC)
        except vm.VmUnavailable as exc:
            failed += 1
            print(f"[WARN] {run.name}: kept ({exc})")
            continue
        if state.get("state") == "pruned":
            pruned += 1
            if not state.get("already_pruned"):
                print(f"[INFO] {run.name}: spool reclaimed ({len(state.get('files', []))} files).")
        else:
            failed += 1
            print(f"[WARN] {run.name}: kept ({state})")
    print(f"[INFO] Spool pruning: {pruned} reclaimed or already clean, {failed} kept, "
          f"{skipped} from before supervised spooling.")
    return 1 if failed else 0


def _runs_clean(*, yes: bool, older_than: float | None, tests: bool, errored: bool) -> int:
    """`pai runs clean` - old test runs and errored runs that recorded almost nothing."""
    import shutil

    from gpu_power_monitor.runs_view import ERRORED_GRACE_DAYS, TEST_MAX_AGE_DAYS, cleanup_candidates

    if not tests and not errored:
        tests = errored = True
    candidates = cleanup_candidates(
        _run_entries(), tests=tests, errored=errored,
        test_age_days=older_than if older_than is not None else TEST_MAX_AGE_DAYS,
        errored_age_days=older_than if older_than is not None else ERRORED_GRACE_DAYS,
    )
    if not candidates:
        print("[INFO] Nothing to clean up.")
        return 0
    for entry, why in candidates:
        print(f"  {entry.path.name}   ({why})")
    if not yes:
        print(f"[INFO] {len(candidates)} run(s) would be deleted. Re-run with --yes to delete them.")
        return 0
    failed = 0
    for entry, _ in candidates:
        try:
            shutil.rmtree(entry.path)
        except OSError as exc:
            failed += 1
            print(f"[WARN] Could not delete {entry.path.name}: {exc}")
    print(f"[INFO] Deleted {len(candidates) - failed} run(s).")
    return 1 if failed else 0


def run_status(*, banner: bool = False, as_json: bool = False) -> int:
    """`pai status` - who is measuring, campaign reservations, archive health.

    ``--banner`` (the login script) prints nothing at all when the DAQ is free
    and archiving is healthy, so ordinary logins stay quiet. ``--json`` is for
    programs (pai-campaign waits on it before resuming).
    """
    from gpu_power_monitor.activity import status_lines

    if as_json:
        import json

        from gpu_power_monitor.activity import status_record

        record = status_record(_state_dir())
        if record.get("reservation"):
            record["reservation"] = {k: v for k, v in record["reservation"].items() if k != "token"}
        print(json.dumps(record, indent=2, sort_keys=True))
        return 0

    lines = status_lines(_state_dir(), include_idle=not banner)
    if banner and lines:
        print("--- PAI GPU power measurement " + "-" * 30)
        for line in lines:
            print(line)
        print("-" * 60)
        return 0
    for line in lines:
        print(line)
    return 0


def run_reserve(action: str, *, name: str | None, token: str | None, until: str | None,
                hours: float | None, gpus: str | None, pid: int | None, operator: str | None,
                by: str | None = None, reason: str | None = None) -> int:
    """`pai reserve set|clear|pause|resume` - campaign-level reservation (used by pai-campaign)."""
    import datetime as dt
    import getpass

    from gpu_power_monitor.activity import RunBlocked, clear_reservation, set_reservation

    folder = _state_dir()
    if action in ("pause", "resume"):
        from gpu_power_monitor.activity import pause_reservation, resume_reservation

        if not token:
            print(f"[ERROR] pai reserve {action} needs --token.")
            return 2
        ok = pause_reservation(folder, token=token, by=by or "", reason=reason or "") if action == "pause" \
            else resume_reservation(folder, token=token)
        print(f"[INFO] Reservation {'paused' if action == 'pause' else 'resumed'}." if ok
              else "[ERROR] No reservation with that token.")
        return 0 if ok else 1
    if action == "clear":
        if clear_reservation(folder, token):
            print("[INFO] Reservation cleared.")
        else:
            print("[INFO] No matching reservation.")
        return 0
    if not name or not token:
        print("[ERROR] pai reserve set needs --name and --token.")
        return 2
    if hours is not None and until is None:
        until = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)).isoformat(timespec="seconds")
    try:
        operator = operator or getpass.getuser()
    except Exception:
        operator = operator or ""
    try:
        set_reservation(folder, name=name, token=token, until=until, operator=operator,
                        gpus=gpus or "", pid=pid)
    except (RunBlocked, OSError) as exc:
        print(f"[ERROR] {exc}")
        return 1
    print(f"[INFO] Reserved for {name}" + (f" until {until}" if until else "") + ".")
    return 0


def run_dataset_index(root: Path, *, out: Path | None, exclusions: Path | None) -> int:
    """`pai dataset index` - index.csv / partial.csv / excluded.csv from run manifests."""
    from gpu_power_monitor.dataset import build_index, load_exclusions, write_index

    root = Path(root)
    if not root.is_dir():
        print(f"[ERROR] No such folder: {root}")
        return 1
    if exclusions is None:
        default = _repo_root() / "configs" / "dataset-exclusions.yaml"
        exclusions = default if default.exists() else None
    try:
        tables = build_index(root, load_exclusions(exclusions))
    except ValueError as exc:
        print(f"[ERROR] {exc}")
        return 1
    written = write_index(tables, out or Path("dataset-index"))
    print(f"[INFO] {len(tables['index'])} runs indexed, {len(tables['partial'])} partial, "
          f"{len(tables['excluded'])} excluded.")
    for path in written.values():
        print(f"[INFO] Wrote {path}")
    return 0


def run_devices(config_path: Path | None = None) -> int:
    """List connected NI-DAQ devices so the user can confirm the device name."""
    from gpu_power_monitor.config import load_config

    config = load_config(config_path or _default_config())
    if config.vm.enabled:
        from gpu_power_monitor import vm

        try:
            proc = vm.run_pai(config.vm, ["devices"])
        except vm.VmUnavailable as exc:
            print(f"[ERROR] {exc}")
            return 1
        print((proc.stdout or proc.stderr).rstrip())
        return proc.returncode
    try:
        import nidaqmx.system
    except ImportError:
        print(
            "[ERROR] nidaqmx is not installed. Install hardware extras first:\n"
            "        pip install -e .[hardware]"
        )
        return 1

    system = nidaqmx.system.System.local()
    devices = list(system.devices)
    if not devices:
        print("[INFO] No NI-DAQ devices detected. Check connections and NI-DAQmx driver.")
        return 1

    print("Connected NI-DAQ devices:")
    for device in devices:
        try:
            product = device.product_type
        except Exception:
            product = "?"
        print(f"  {device.name}  ({product})")
    config_file = Path(config_path or _default_config())
    configured = config.channels.device
    if any(device.name == configured for device in devices):
        print(f"\n{config_file.name} uses {configured}: matches.")
    else:
        print(
            f"\nSet channels.device in configs/{config_file.name} to the name shown above "
            f"(currently '{configured}')."
        )
    return 0


def run_hardware(
    *,
    simulate: bool,
    display: bool,
    name: str | None = None,
    test: bool = False,
    gpus: str | None = None,
    nvml_gpus: str | None = None,
    port: int | None = None,
    config_path: Path | None = None,
    duration_sec: float | None = None,
    workload_seconds: float | None = None,
    run_id: str | None = None,
    operator: str | None = None,
    machine: str | None = None,
    workload: list[str] | None = None,
    during_campaign: bool = False,
) -> int:
    import dataclasses
    import threading
    import math
    port = port or _default_port()
    for value in (duration_sec, workload_seconds):
        if value is not None and (not math.isfinite(value) or value <= 0):
            print("[ERROR] Durations must be finite and positive.")
            return 2

    from gpu_power_monitor.acquisition import acquire, with_measurement_name
    from gpu_power_monitor.config import load_config, select_gpus
    from gpu_power_monitor.utils import runs_root, sanitize_folder_name, unique_run_dir

    config = with_measurement_name(
        load_config(config_path or _default_config()),
        name or (run_id if run_id else auto_run_name(test=test)),
    )
    if machine:
        config = dataclasses.replace(config, machine=machine)
    elif not config.machine:
        import socket

        config = dataclasses.replace(config, machine=socket.gethostname())
    if operator:
        config = dataclasses.replace(config, operator=operator)
    elif not config.operator:
        import getpass

        try:
            config = dataclasses.replace(config, operator=getpass.getuser())
        except Exception:
            pass
    try:
        config = select_gpus(config, gpus)
    except ValueError as exc:
        print(f"[ERROR] {exc}")
        return 1
    if nvml_gpus:
        import re
        ids = tuple(nvml_gpus.split(","))
        if len(ids) != len(config.channels.gpus) or len(set(ids)) != len(ids) or any(
            not re.fullmatch(r"(?:[0-9]+|GPU-[A-Za-z0-9-]+)", x) for x in ids
        ):
            print("[ERROR] --nvml-gpus needs one distinct NVML index or UUID per DAQ GPU.")
            return 2
        config = dataclasses.replace(config, remote=dataclasses.replace(config.remote, gpu_ids=ids, required=True))
    if len(config.channels.gpus) < 4:
        print(f"[INFO] Measuring: {', '.join(config.channels.labels)}")
    if test:
        config = dataclasses.replace(config, test_run=True)

    # --run-id: the caller picks the exact folder name (no timestamp appended),
    # so a controller on another machine (the gamma2 host) knows the run path
    # before acquisition starts. Refused if the folder already exists.
    explicit_dir: Path | None = None
    if run_id:
        if sanitize_folder_name(run_id) != run_id.strip():
            print(f"[ERROR] --run-id contains characters not allowed in a folder name: {run_id!r}")
            return 1
        explicit_dir = runs_root(config.storage.output_root, test=test) / run_id.strip()
        if explicit_dir.exists():
            print(f"[ERROR] Run folder already exists: {explicit_dir}")
            return 1

    if config.vm.enabled and not simulate and explicit_dir is None:
        # Name the run now so the lock (and anyone asking `pai status`) can say
        # which run holds the DAQ.
        import datetime as dt

        base = sanitize_folder_name(config.measurement_name)
        run_id = f"{base}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}"
        explicit_dir = runs_root(config.storage.output_root, test=test) / run_id
        if explicit_dir.exists():
            print(f"[ERROR] Run folder already exists: {explicit_dir}")
            return 1

    if simulate:
        return _hardware_body(config, simulate=simulate, display=display, test=test, gpus=gpus, port=port,
                              run_id=run_id, explicit_dir=explicit_dir, workload=workload,
                              config_path=config_path, duration_sec=duration_sec,
                              workload_seconds=workload_seconds)
    from gpu_power_monitor.activity import RunBlocked, RunLock, expected_end

    # Shown by `pai status` so someone with a short job can decide to wait.
    planned = duration_sec or ((workload_seconds + 120) if workload_seconds else None)
    try:
        with RunLock(_state_dir(), run_id=explicit_dir.name if explicit_dir else config.measurement_name,
                     operator=config.operator, gpus=gpus or ",".join(config.channels.labels), test=test,
                     during_campaign=during_campaign, expected_end=expected_end(planned)):
            return _hardware_body(config, simulate=simulate, display=display, test=test, gpus=gpus,
                                  port=port, run_id=run_id, explicit_dir=explicit_dir, workload=workload,
                                  config_path=config_path, duration_sec=duration_sec,
                                  workload_seconds=workload_seconds)
    except RunBlocked as exc:
        print(f"[ERROR] {exc}")
        return 3


def _hardware_body(config, *, simulate, display, test, gpus, port, run_id, explicit_dir, workload,
                   config_path, duration_sec, workload_seconds) -> int:
    import threading

    from gpu_power_monitor.acquisition import acquire
    from gpu_power_monitor.utils import runs_root, unique_run_dir

    if config.vm.enabled and not simulate:
        # gamma2: the DAQ is in the VM. Same run, started over there.
        return _run_hardware_in_vm(
            config, display=display, test=test, gpus=gpus, port=port,
            run_id=run_id, explicit_dir=explicit_dir, workload=workload,
            config_name=_vm_config_name(config_path or _default_config()), duration_sec=duration_sec,
            workload_seconds=workload_seconds,
        )

    if not display and not workload:
        # Headless (developer): acquisition in the foreground, Ctrl+C to stop
        # (or `pai stop <run>` from any machine that sees the run folder).
        run_dir = acquire(config, simulate=simulate, duration_sec=duration_sec, run_dir=explicit_dir)
        return _finish_hardware_run(run_dir, config)

    # Demo / workload: acquisition in a background thread; the foreground is the
    # dashboard, or the workload command (acquisition stops when it exits).
    from gpu_power_monitor.web import serve

    run_dir = explicit_dir or unique_run_dir(
        runs_root(config.storage.output_root, test=test), config.measurement_name
    )
    stop = threading.Event()
    acquisition_errors = []

    def _background_acquire() -> None:
        try:
            acquire(config, simulate=simulate, run_dir=run_dir, stop_event=stop, duration_sec=duration_sec)
        except Exception as exc:  # surface, don't kill the dashboard
            acquisition_errors.append(exc)
            print(f"[ERROR] Acquisition stopped: {exc}")

    thread = threading.Thread(target=_background_acquire, daemon=True)
    thread.start()

    display_cfg = _display_cfg(config)
    httpd = None
    workload_code = 0
    try:
        if display and workload:
            from gpu_power_monitor.web.server import start_server

            httpd, _ = start_server(run_dir, display=display_cfg, host=config.display.host, port=port,
                                    open_browser=not config.vm.enabled)
        if workload:
            workload_code = _run_workload(workload, run_dir,
                          abort_if=lambda: None if thread.is_alive() else "Acquisition stopped")
        else:
            serve(run_dir, display=display_cfg, host=config.display.host, port=port,
                  open_browser=not config.vm.enabled)
    finally:
        stop.set()
        thread.join(timeout=15.0)
        if httpd is not None:
            from gpu_power_monitor.web.server import stop_server

            stop_server(httpd)
    if thread.is_alive():
        print(f"[ERROR] Acquisition did not finish; inspect {run_dir}")
        return 1
    if acquisition_errors:
        return 1
    return _finish_hardware_run(run_dir, config, workload_code)


def _display_cfg(config) -> dict:
    return {
        "window_sec": config.display.window_sec,
        "refresh_ms": config.display.refresh_ms,
        "stale_after_sec": config.display.stale_after_sec,
        "y_limits": config.display.y_limits,
        "fullscreen": config.display.fullscreen,
    }


def _run_workload(workload: list[str], run_dir: Path | None = None, abort_if=None, timeout_sec=None) -> int:
    """Run the bracketed workload command; its exit code is reported, not raised.

    The workload sees ``PAI_RUN_DIR`` / ``PAI_RUN_ID`` so it can write its own
    logs into the run folder (``<run>/workload/``), where they are archived
    with the measurement. ``abort_if`` is polled once a second; when it returns
    a message, the acquisition has died and the workload is stopped at once
    rather than running on unmeasured.
    """
    import os
    import subprocess

    env = dict(os.environ)
    if run_dir is not None:
        env["PAI_RUN_DIR"] = str(run_dir)
        env["PAI_RUN_ID"] = run_dir.name
    print(f"[INFO] Running workload: {' '.join(workload)}")
    try:
        proc = subprocess.Popen(workload, env=env, start_new_session=True)
    except FileNotFoundError:
        print(f"[ERROR] Workload command not found: {workload[0]}")
        return 127

    def _end(signal_name: str) -> None:
        if os.name != "nt":
            import signal
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        else:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if os.name != "nt":
                import signal
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                proc.kill()
            proc.wait(timeout=10)
        print(f"[INFO] Workload {signal_name}.")

    started = time.monotonic()
    try:
        while True:
            code = proc.poll()
            if code is not None:
                break
            reason = abort_if() if abort_if is not None else None
            if timeout_sec is not None and time.monotonic()-started >= timeout_sec:
                reason = "Workload exceeded its execution/drain deadline"
            if reason:
                print(f"[ERROR] {reason}")
                _end("stopped - the measurement ended")
                return 1
            time.sleep(1.0)
    except KeyboardInterrupt:
        _end("interrupted - stopping acquisition")
        return 130
    print(f"[INFO] Workload finished (exit {code}) - stopping acquisition.")
    return code


def _acquisition_failed(run_dir: Path) -> str | None:
    """Message when the run's manifest says the acquisition is no longer running."""
    from gpu_power_monitor.manifest import load_manifest

    try:
        data = load_manifest(run_dir)
    except (FileNotFoundError, ValueError, OSError):
        return None
    status = data.get("status", "running")
    if status == "running":
        return None
    detail = str(data.get("error") or "").strip().splitlines()
    return f"Acquisition ended with status {status}" + (f": {detail[0]}" if detail else "")


def _vm_config_name(config_path: Path | None) -> str | None:
    """Which configs/<name>.yaml the VM should load: the one named here, as
    long as it is one of this repo's configs (the VM has the same checkout).
    None means the VM uses its default."""
    if config_path is None:
        return None
    path = Path(config_path).resolve()
    try:
        rel = path.relative_to((_repo_root() / "configs").resolve())
    except ValueError:
        raise SystemExit(
            f"[ERROR] On gamma2 the config must live in {_repo_root() / 'configs'} so the VM "
            f"has the same file; got {config_path}"
        )
    return None if rel.name == "default.yaml" else rel.as_posix()


def _run_hardware_in_vm(
    config, *, display: bool, test: bool, gpus: str | None, port: int,
    run_id: str | None, explicit_dir: Path | None, workload: list[str] | None,
    config_name: str | None = None, duration_sec: float | None = None,
    workload_seconds: float | None = None,
) -> int:
    """`pai hardware` on gamma2: start the run inside the VM, watch it from here."""
    import datetime as dt

    from gpu_power_monitor import vm
    from gpu_power_monitor.utils import request_stop, runs_root, sanitize_folder_name

    if explicit_dir is None:
        base = sanitize_folder_name(config.measurement_name)
        run_id = f"{base}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}"
        explicit_dir = runs_root(config.storage.output_root, test=test) / run_id
        if explicit_dir.exists():
            print(f"[ERROR] Run folder already exists: {explicit_dir}")
            return 1
    run_dir = explicit_dir
    log_path = Path(config.storage.output_root) / ".pai" / f"{run_dir.name}.log"
    try:
        proc = vm.start_acquisition(
            config.vm, run_id=run_dir.name, operator=config.operator, machine=config.machine,
            test=test, gpus=gpus, log_path=log_path, config_name=config_name,
            duration_sec=duration_sec, maximum_sec=(workload_seconds or duration_sec or 86400) + 600,
            **({"nvml_gpus": list(config.remote.gpu_ids)} if config.remote.gpu_ids else {}),
        )
        print(f"[INFO] Starting acquisition in VM {config.vm.name or config.vm.host} ...")
        vm.wait_for_start(run_dir, proc, config.vm.start_timeout_sec, log_path)
        if config.remote.gpu_ids:
            scope = getattr(getattr(proc, "lease", None), "state", {}).get("progress", {})
            if (scope.get("nvml_gpus") != list(config.remote.gpu_ids)
                    or scope.get("daq_labels") != list(config.channels.labels)
                    or scope.get("power_average_samples") != config.processing.power_average_samples):
                raise vm.VmUnavailable("Windows measurement scope/config is not confirmed; update the VM before research collection")
    except vm.VmUnavailable as exc:
        print(f"[ERROR] {exc}")
        if 'proc' in locals() and getattr(proc, "lease", None):
            try:
                vm.control(config.vm, run_dir.name, "stop", "startup_failed")
            except vm.VmUnavailable:
                pass
            proc.lease.close()
        return 1
    print(f"[INFO] Run directory: {run_dir}", flush=True)

    httpd = None
    if display:
        from gpu_power_monitor.web.server import start_server

        httpd, _ = start_server(run_dir, display=_display_cfg(config), host=config.display.host,
                                port=port, open_browser=False)
    else:
        print('[INFO] Dashboard: pai dashboard latest   (menu option 3)')
    print(f'[INFO] Stop with Ctrl+C here, or from any shell: pai stop "{run_dir.name}"')

    status = "running"
    workload_code = 0
    lease = getattr(proc, "lease", None)
    def stop_vm(reason):
        if lease:
            try:
                vm.control(config.vm, run_dir.name, "stop", reason)
            except vm.VmUnavailable as exc:
                print(f"[WARN] Stop unconfirmed: {exc}; supervisor lease will expire.")
        else:
            request_stop(run_dir)
    def failure():
        if lease and lease.failure():
            return lease.failure()
        return _acquisition_failed(run_dir)
    try:
        if workload:
            workload_code = _run_workload(workload, run_dir, abort_if=failure,
                                          timeout_sec=(workload_seconds + 120) if workload_seconds else None)
            print("[INFO] Stopping acquisition in the VM ...")
            stop_vm("workload_completed" if workload_code == 0 else "workload_failed")
        status = vm.wait_for_end(run_dir, proc, timeout_sec=(960 if workload else (duration_sec or 86400) + 960))
    except KeyboardInterrupt:
        workload_code = 130 if workload else 0
        print("\n[INFO] Stopping acquisition in the VM (this takes a few seconds) ...")
        stop_vm("user_stop")
        status = vm.wait_for_end(run_dir, proc, timeout_sec=960)
    finally:
        if lease:
            lease.close()
        if httpd is not None:
            from gpu_power_monitor.web.server import stop_server

            stop_server(httpd)
    if status in {"running", "error", "interrupted"} and lease:
        print(f"[ERROR] VM supervision ended: {lease.state}")
        return 1
    if status == "running":
        print(f"[WARN] The run did not finalize; check {log_path} and `pai runs list`.")
        return 1
    return _finish_hardware_run(run_dir, config, workload_code)


def _finish_hardware_run(run_dir: Path, config, workload_code: int = 0) -> int:
    """Only a completed acquisition with a successful workload is success."""
    from gpu_power_monitor.manifest import load_manifest, update_manifest

    try:
        data = load_manifest(run_dir)
    except (OSError, ValueError) as exc:
        print(f"[ERROR] Cannot confirm acquisition completion: {exc}")
        return 1
    if data.get("status") != "completed":
        print(f"[ERROR] Acquisition did not complete: {run_dir} "
              f"(status {data.get('status')}; {data.get('error', 'see VM log')})")
        return 1
    if data.get("supervision") and data.get("storage", {}).get("status") != "verified":
        print("[ERROR] Measurement export is unverified; run is not successful.")
        return 1
    if workload_code:
        update_manifest(run_dir, status="error", archive_status="archive_error",
                        workload_exit_code=workload_code, error=f"Workload exited with code {workload_code}")
        print(f"[ERROR] Workload failed with exit {workload_code}; run is not successful: {run_dir}")
        return workload_code if workload_code > 0 else 1
    from gpu_power_monitor.manifest import load_workload_meta, build_file_inventory
    files = [item for item in data.get("files", []) if not item["path"].startswith("workload/")]
    try:
        workload_dir = run_dir / "workload"
        if workload_dir.is_dir():
            for item in build_file_inventory(workload_dir, deadline=time.monotonic()+300):
                files.append(dict(item, path="workload/" + item["path"]))
    except (OSError, ValueError) as exc:
        update_manifest(run_dir, status="error", archive_status="archive_error", error=str(exc))
        print(f"[ERROR] Workload file verification failed: {exc}")
        return 1
    update_manifest(run_dir, acquisition_status="completed", workload_status="completed",
                    workload=load_workload_meta(run_dir), files=files)
    print(f"[INFO] Completed run: {run_dir} (status completed)")
    _auto_push(run_dir, config)
    return 0


def _auto_push(run_dir: Path, config) -> None:
    """Submit the completed run to Globus if auto-push is on. Never raises —
    every failure leaves the run safely un-archived with a retry hint."""
    from gpu_power_monitor import globus_push
    from gpu_power_monitor.manifest import load_manifest

    gcfg = config.storage.globus
    try:
        data = load_manifest(run_dir)
    except (FileNotFoundError, ValueError):
        return
    if data.get("status") != "completed":
        return  # errored or still-open runs: the sweep triages them (partial runs are archived)
    if data.get("run_kind", "archive") == "test":
        print(f'[INFO] Test run - kept local, not archived. Delete anytime with: pai runs delete "{run_dir.name}"')
        return
    if not gcfg.auto_push:
        return
    retry_hint = f'pai archive push "{run_dir}"  (or menu option 5)'
    reason = globus_push.globus_unready_reason(gcfg)
    if reason:
        print(f"[INFO] Skipping archive push: {reason}")
        print(f"[INFO] Archive later with: {retry_hint}")
        return
    try:
        task_id = globus_push.push_run(run_dir, gcfg, config.storage.archive_root)
    except Exception as exc:
        print(f"[WARN] Archive push failed: {exc}")
        print(f"[INFO] Retry with: {retry_hint}")
        if isinstance(exc, globus_push.GlobusUnavailable) and exc.kind in ("session", "consent", "login"):
            from gpu_power_monitor.activity import record_archive_health

            record_archive_health(_state_dir(), ok=False, reason=str(exc))
        return
    print(f"[INFO] Archive transfer submitted (Globus task {task_id}).")
    print("[INFO] Globus queues and retries while the cluster is down; "
          "check with `pai archive status` or menu option 5.")


# --------------------------------------------------------------------------- #
# Interactive menu (lab-demo persona)
# --------------------------------------------------------------------------- #
_ARCHIVE_LABELS = {
    "local_only": "local only",
    "ready_to_archive": "ready to archive",
    "transfer_pending": "transfer pending",
    "archived_verified": "archived",
    "cleanup_eligible": "archived, cleanup eligible",
    "push_failed": "PUSH FAILED",
    "archive_error": "ARCHIVE ERROR",
}


def _archive_label(run: Path) -> str:
    """Short human-readable archive state of a run (for menu listings)."""
    from gpu_power_monitor.manifest import load_manifest

    try:
        data = load_manifest(run)
    except (FileNotFoundError, ValueError, OSError):
        return "no manifest"
    is_test = data.get("run_kind", "archive") == "test"
    if data.get("run_kind") == "partial":
        status = data.get("archive_status", "local_only")
        recorded = data.get("partial", {}).get("recorded_seconds")
        length = f", {recorded / 3600:.1f} h of data" if isinstance(recorded, (int, float)) and recorded >= 3600 \
            else (f", {recorded / 60:.0f} min of data" if isinstance(recorded, (int, float)) else "")
        return f"partial{length}, {_ARCHIVE_LABELS.get(status, status)}"
    if data.get("status") == "running":
        from gpu_power_monitor.supervisor import read_json
        supervision = read_json(run / "supervisor_status.json")
        if time.time()-supervision.get("generated_at_epoch", 0) < 60:
            phase = supervision.get("state")
            if phase in {"starting", "stopping", "finalizing", "exporting"}:
                return f"run {phase}"
        from gpu_power_monitor.live_buffer import read_live_status
        if read_live_status(run, stale_after_sec=60).state != "LIVE":
            return "status stale; VM verification needed"
        return "test run in progress" if is_test else "run in progress"
    if data.get("status") == "interrupted":
        return "run interrupted"
    if data.get("status") == "error":
        return "run errored"
    if is_test:
        return "test run (local only)"
    status = data.get("archive_status", "local_only")
    return _ARCHIVE_LABELS.get(status, status)


def _refresh_pending_transfers() -> None:
    """Quick pass over runs with a pending Globus transfer; updates statuses.

    Quiet and best-effort: menu startup must never block on Globus problems.
    """
    from gpu_power_monitor import globus_push
    from gpu_power_monitor.manifest import load_manifest

    for run in _list_runs():
        try:
            data = load_manifest(run)
        except (FileNotFoundError, ValueError, OSError):
            continue
        if data.get("archive_status") != "transfer_pending":
            continue
        try:
            new_status = globus_push.check_task(run)
        except Exception:
            return  # globus unavailable right now - statuses refresh next time
        if new_status == "archived_verified":
            print(f"[INFO] Archive completed: {run.name}")
        elif new_status == "push_failed":
            print(f"[WARN] Archive transfer FAILED: {run.name} - see menu option 5.")
        elif new_status == "transfer_pending":
            try:
                hint = load_manifest(run).get("archive", {}).get("last_hint")
            except (FileNotFoundError, ValueError, OSError):
                continue
            if hint:
                print(f"[INFO] Archive transfer waiting ({run.name}): {hint}")


def _choose_run(prompt: str, annotate=None) -> Path | None:
    """Show a numbered list of past runs (newest first) and return the pick."""
    runs = _list_runs()
    if not runs:
        print("[INFO] No runs found under output/.")
        return None
    print(prompt)
    for idx, run in enumerate(runs, start=1):
        suffix = f"   [{annotate(run)}]" if annotate else ""
        print(f"  {idx}) {run.name}{suffix}")
    raw = input(f"Select [1-{len(runs)}] (blank = cancel): ").strip()
    if not raw:
        return None
    try:
        pick = int(raw)
    except ValueError:
        print("[WARN] Not a number.")
        return None
    if not 1 <= pick <= len(runs):
        print("[WARN] Out of range.")
        return None
    return runs[pick - 1]


def _menu_archive() -> int:
    """Menu option 5: plain-English archive status + push, per run."""
    from gpu_power_monitor import globus_push
    from gpu_power_monitor.config import load_config
    from gpu_power_monitor.manifest import load_manifest

    run = _choose_run("Past runs (newest first):", annotate=_archive_label)
    if run is None:
        return 1
    config = load_config(_default_config())
    data = load_manifest(run)
    archive = data.get("archive", {})
    status = data.get("archive_status", "local_only")

    if data.get("status") == "running":
        print("[INFO] This run is still in progress - it archives after it completes.")
        return 0
    if data.get("run_kind", "archive") == "test":
        print("[INFO] This is a test run - it stays local and is never archived.")
        print("[INFO] To archive it after all, promote it first (menu option 6).")
        return 0
    if status == "transfer_pending":
        print("[INFO] A Globus transfer is pending - checking...")
        try:
            status = globus_push.check_task(run)
        except Exception as exc:
            print(f"[WARN] Could not reach Globus: {exc}")
        data = load_manifest(run)
        archive = data.get("archive", {})
    if status in ("archived_verified", "cleanup_eligible"):
        print(f"[INFO] Archived to: {archive.get('destination')}")
        print(f"[INFO] Verified at: {archive.get('verified_at')}")
        return 0
    if status == "transfer_pending":
        print(f"[INFO] Transfer still pending (Globus task {archive.get('task_id')}).")
        print(f"[INFO] Last status: {archive.get('last_status', 'queued')}")
        print("[INFO] Globus keeps retrying (e.g. while the cluster is down) - nothing to do.")
        return 0
    if status == "push_failed":
        print(f"[WARN] The last transfer failed: {archive.get('last_error', 'unknown error')}")
    if data.get("status") != "completed":
        print(f"[WARN] Run is not completed (status: {data.get('status')!r}) - cannot archive.")
        return 1

    # ready_to_archive / local_only / push_failed retry
    reason = globus_push.globus_unready_reason(config.storage.globus)
    if reason:
        print(f"[INFO] Cannot push from here yet: {reason}")
        print("[INFO] Manual fallback: transfer the folder with Globus Connect Personal, then run:")
        print(f'       pai archive mark-archived "{run}"')
        return 1
    answer = input(f"Push '{run.name}' to the archive now? [Y/n]: ").strip().lower()
    if answer.startswith("n"):
        return 0
    try:
        task_id = globus_push.push_run(run, config.storage.globus, config.storage.archive_root)
    except Exception as exc:
        print(f"[WARN] Push failed: {exc}")
        return 1
    print(f"[INFO] Transfer submitted (Globus task {task_id}).")
    print("[INFO] Globus queues and retries while the cluster is down; this menu refreshes the status.")
    return 0


def _menu_test_runs() -> int:
    """Menu option 6: promote or delete test runs; mark un-archived runs as test."""
    from gpu_power_monitor.archive import delete_test_run, run_kind, set_run_kind
    from gpu_power_monitor.manifest import load_manifest

    run = _choose_run("Runs (newest first):", annotate=_archive_label)
    if run is None:
        return 1
    try:
        data = load_manifest(run)
    except (FileNotFoundError, ValueError, OSError):
        print("[WARN] This run has no readable manifest - manage it by hand.")
        return 1
    if data.get("status") == "running":
        print("[INFO] This run is still in progress - manage it after it completes.")
        return 0
    try:
        if run_kind(data) == "test":
            answer = input(
                "Test run: [p]romote to archive-bound, [d]elete from disk, blank = cancel: "
            ).strip().lower()
            if answer.startswith("p"):
                set_run_kind(run, "archive")
                _relocate_run(run, test=False)
                print(f"[INFO] '{run.name}' is now archive-bound - push it via menu option 5.")
            elif answer.startswith("d"):
                confirm = input(f"Delete '{run.name}' permanently? [y/N]: ").strip().lower()
                if confirm.startswith("y"):
                    delete_test_run(run)
                    print(f"[INFO] Deleted test run: {run.name}")
            return 0
        if data.get("archive_status") in ("transfer_pending", "archived_verified", "cleanup_eligible"):
            print("[INFO] This run is already on (or on its way to) the cluster archive - "
                  "it cannot become a test run.")
            return 0
        answer = input(
            f"Mark '{run.name}' as a test run (stays local, never archived)? [y/N]: "
        ).strip().lower()
        if answer.startswith("y"):
            set_run_kind(run, "test")
            _relocate_run(run, test=True)
            print("[INFO] Marked as a test run - delete it anytime via this menu.")
    except (RuntimeError, FileNotFoundError) as exc:
        print(f"[WARN] {exc}")
        return 1
    return 0


def interactive_menu() -> int:
    print("PAI hardware - GPU power monitor")
    print("=================================")
    _refresh_pending_transfers()
    print("  1) Start measurement (headless)        [developer]")
    print("  2) Start measurement + live dashboard   [demo]")
    print("     (Ctrl+C stops the run; `pai stop latest` from another shell does too)")
    print("  3) Open dashboard - latest run (live)    [demo]")
    print("  4) Open dashboard - replay a past run    [demo]")
    print("  5) Archive a run (Globus -> cluster archive)")
    print("  6) Manage a test run (promote / delete)")
    print("  7) Fetch NVML files from gamma (retry for a past run)")
    print("  8) Quit")
    choice = input("Select [1-8]: ").strip()
    if choice in {"1", "2"}:
        test = input("Test run? Stays local, never archived [y/N]: ").strip().lower().startswith("y")
        auto = _TEST_NAME_PREFIX if test else _AUTO_NAME_PREFIX
        name = input(f"Measurement name (blank = auto '{auto} N'): ").strip() or None
        gpus = input("GPUs to measure (e.g. 1 or GPU1,GPU3; blank = all): ").strip() or None
        simulate = input("Use simulated data (no NI hardware)? [y/N]: ").strip().lower().startswith("y")
        return run_hardware(simulate=simulate, display=(choice == "2"), name=name, test=test, gpus=gpus)
    if choice == "3":
        latest = _latest_run()
        if latest is None:
            print("[INFO] No runs found under output/.")
            return 1
        print(f"[INFO] Opening latest run: {latest.name}")
        return run_dashboard(latest, fullscreen=True)
    if choice == "4":
        run = _choose_run("Past runs (newest first):")
        if run is None:
            return 1
        return run_dashboard(run, replay=True, fullscreen=True)
    if choice == "5":
        return _menu_archive()
    if choice == "6":
        return _menu_test_runs()
    if choice == "7":
        run = _choose_run("Past runs (newest first):", annotate=_archive_label)
        if run is None:
            return 1
        return run_fetch(run)
    if choice == "8":
        return 0
    print("[WARN] Unrecognized choice.")
    return 1


# --------------------------------------------------------------------------- #
# Argument parsing
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pai", description="PAI GPU power monitor.")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("devices", help="List connected NI-DAQ devices.")

    p_hw = sub.add_parser("hardware", help="Start acquisition.")
    p_hw.add_argument("--simulate", action="store_true", help="Run without NI hardware.")
    p_hw.add_argument("--display", action="store_true", help="Also open the live dashboard.")
    p_hw.add_argument("--name", help="Measurement name for this run.")
    p_hw.add_argument(
        "--test",
        action="store_true",
        help="Test run: stays local, never archived; delete at will with `pai runs delete`.",
    )
    p_hw.add_argument(
        "--gpus",
        help="Measure only these GPUs: labels or 1-based indices, comma-separated "
        '(e.g. "1", "GPU1,GPU3"). Default: all configured GPUs.',
    )
    p_hw.add_argument("--nvml-gpus", help="Physical NVML indices or UUIDs matching --gpus; requires telemetry.")
    p_hw.add_argument("--port", type=int, help="Dashboard port (with --display; default PAI_DASHBOARD_PORT, else 8000).")
    p_hw.add_argument("--config", help="Config YAML (default: PAI_CONFIG, else configs/default.yaml).")
    p_hw.add_argument("--duration-sec", type=float, help="Finite acquisition duration, including VM mode.")
    p_hw.add_argument("--workload-seconds", type=float, help="Expected workload window; drain capped at 120 seconds.")
    p_hw.add_argument(
        "--run-id",
        help="Exact run folder name to create (no timestamp appended); refused if it exists. "
        "Lets a controller on another machine know the run path up front.",
    )
    p_hw.add_argument(
        "--operator",
        help="Who is starting this run; recorded in the manifest (default: PAI_OPERATOR env, else your username).",
    )
    p_hw.add_argument(
        "--machine",
        help="Which machine the GPUs under measurement live in; recorded in the manifest "
             "(default: PAI_MACHINE env, else this hostname).",
    )
    p_hw.add_argument(
        "--during-campaign", action="store_true",
        help="Start even though a campaign has reserved this machine (only for tests coordinated with "
             "the campaign owner; the run still refuses if another run holds the DAQ).",
    )
    p_hw.add_argument(
        "workload", nargs=argparse.REMAINDER,
        help="Optional: `-- CMD ...` runs CMD while acquiring and stops the run when it exits.",
    )

    p_stop = sub.add_parser("stop", help="Ask a running acquisition to stop cleanly.")
    p_stop.add_argument("run", help="Run directory or name under output/ (or 'latest').")

    p_dash = sub.add_parser("dashboard", help="Open a dashboard on a run.")
    p_dash.add_argument("run", help="Run directory under output/, or 'latest' for the newest run.")
    p_dash.add_argument("--replay", action="store_true", help="Force replay of saved CSVs.")
    p_dash.add_argument("--fullscreen", action="store_true", help="Video-wall fullscreen.")
    p_dash.add_argument(
        "--host",
        default=None,
        help="Address to serve on (default: display.host / PAI_DASHBOARD_HOST, normally this machine only; "
        "0.0.0.0 = reachable from the network).",
    )
    p_dash.add_argument("--port", type=int, help="Web dashboard port (default PAI_DASHBOARD_PORT, else 8000).")
    p_dash.add_argument("--no-browser", action="store_true", help="Do not auto-open a browser.")
    p_dash.add_argument("--config", help="Config YAML (default: configs/default.yaml).")

    p_arch = sub.add_parser("archive", help="Archive or inspect a completed run.")
    p_arch.add_argument(
        "action",
        choices=["push", "push-ready", "copy", "verify", "status", "cleanup", "mark-archived"],
    )
    p_arch.add_argument("run", nargs="?", help="Run directory under output/ (not needed for push-ready).")
    p_arch.add_argument("--archived-run-dir")
    p_arch.add_argument("--delete", action="store_true")
    p_arch.add_argument("--config", help="Config YAML (default: configs/default.yaml).")
    p_arch.add_argument("--archive-root", help="Override storage.archive_root from the config.")
    p_arch.add_argument(
        "--destination",
        help="Archived copy's path for mark-archived (default: <archive_root>/<run_id>).",
    )

    p_runs = sub.add_parser("runs", help="List runs, or manage test runs vs archive-bound runs.")
    p_runs.add_argument("action", choices=["list", "summary", "clean", "promote", "demote", "delete",
                                           "recover", "prune-spool"])
    p_runs.add_argument("run", nargs="?", help="Run directory or name (not needed for list/summary/clean).")
    p_runs.add_argument("--all", dest="show_all", action="store_true",
                        help="list: every run (default: counts, runs needing attention, the 15 most recent); "
                             "prune-spool: every archived run.")
    p_runs.add_argument("--state", choices=["running", "errored", "pending", "archived", "partial", "test"],
                        help="list: only runs in this state.")
    p_runs.add_argument("--since", help="list: runs started on or after this date (2026-11-13).")
    p_runs.add_argument("--match", help="list: runs whose name contains this text.")
    p_runs.add_argument("--limit", type=int, default=15, help="list: how many recent runs to show.")
    p_runs.add_argument("--parts", type=int, default=3,
                        help="summary: how many name parts form the campaign prefix (default 3).")
    p_runs.add_argument("--tests", action="store_true", help="clean: test runs only.")
    p_runs.add_argument("--errored", action="store_true", help="clean: near-empty errored runs only.")
    p_runs.add_argument("--older-than", type=float,
                        help="clean: minimum age in days (default 14 for test runs, 7 for errored runs).")
    p_runs.add_argument("--yes", action="store_true", help="clean: actually delete (default: list only).")

    p_status = sub.add_parser("status", help="Who is measuring, campaign reservations, archive health.")
    p_status.add_argument("--banner", action="store_true",
                          help="Print nothing when idle and healthy (for login scripts).")
    p_status.add_argument("--json", dest="as_json", action="store_true", help="Machine-readable (for pai-campaign).")

    p_res = sub.add_parser("reserve", help="Reserve this machine for a campaign (used by pai-campaign).")
    p_res.add_argument("action", choices=["set", "clear", "pause", "resume"])
    p_res.add_argument("--by", help="pause: who paused the campaign.")
    p_res.add_argument("--reason", help="pause: why (shown by pai status).")
    p_res.add_argument("--name", help="Campaign name.")
    p_res.add_argument("--token", help="Secret shared with the campaign's runs (PAI_RESERVATION_TOKEN).")
    p_res.add_argument("--until", help="Expected end, ISO time.")
    p_res.add_argument("--hours", type=float, help="Expected length, instead of --until.")
    p_res.add_argument("--gpus", help="GPUs the campaign uses (shown to others).")
    p_res.add_argument("--pid", type=int, help="Campaign process; the reservation lapses when it exits.")
    p_res.add_argument("--operator", help="Who runs the campaign (default: your username).")

    p_ds = sub.add_parser("dataset", help="Build the dataset index from a folder of runs.")
    p_ds.add_argument("action", choices=["index"])
    p_ds.add_argument("root", help="Folder holding run folders (e.g. /n/holylabs/lexie_lab/Lab/gpu_power_logs).")
    p_ds.add_argument("--out", help="Where to write index.csv, partial.csv, excluded.csv (default: ./dataset-index).")
    p_ds.add_argument("--exclusions", help="run_id: reason file (default: configs/dataset-exclusions.yaml).")

    p_fetch = sub.add_parser("fetch", help="Pull a run's NVML files from gamma (retry).")
    p_fetch.add_argument("run", help="Run directory under output/.")
    p_fetch.add_argument("--config", help="Config YAML (default: configs/default.yaml).")

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        return interactive_menu()

    parser = build_parser()
    args = parser.parse_args(argv)
    import signal
    import threading
    if threading.current_thread() is threading.main_thread():
        def interrupted(signum, frame):
            raise KeyboardInterrupt
        for name in ("SIGTERM", "SIGHUP"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), interrupted)

    if args.command == "devices":
        return run_devices()
    if args.command == "hardware":
        workload = list(args.workload or [])
        if workload and workload[0] == "--":
            workload = workload[1:]
        return run_hardware(
            simulate=args.simulate,
            display=args.display,
            name=args.name,
            test=args.test,
            gpus=args.gpus,
            nvml_gpus=args.nvml_gpus,
            port=args.port,
            config_path=Path(args.config) if args.config else None,
            duration_sec=args.duration_sec,
            workload_seconds=args.workload_seconds,
            run_id=args.run_id,
            operator=args.operator,
            machine=args.machine,
            workload=workload or None,
            during_campaign=args.during_campaign,
        )
    if args.command == "stop":
        return run_stop(args.run)
    if args.command == "dashboard":
        return run_dashboard(
            Path(args.run),
            replay=args.replay,
            fullscreen=args.fullscreen,
            port=args.port,
            open_browser=not args.no_browser,
            config_path=Path(args.config) if args.config else None,
            host=args.host,
        )
    if args.command == "archive":
        if args.action == "push-ready":
            return run_push_ready(config_path=Path(args.config) if args.config else None)
        if not args.run:
            parser.error("archive: a run is required for this action")
        return run_archive(
            args.action,
            Path(args.run),
            archived_run_dir=Path(args.archived_run_dir) if args.archived_run_dir else None,
            delete=args.delete,
            config_path=Path(args.config) if args.config else None,
            archive_root=args.archive_root,
            destination=Path(args.destination) if args.destination else None,
        )
    if args.command == "runs":
        return run_runs(args.action, args.run, show_all=args.show_all, state=args.state, since=args.since,
                        match=args.match, limit=args.limit, parts=args.parts, yes=args.yes,
                        older_than=args.older_than, tests=args.tests, errored=args.errored,
                        all_runs=args.show_all)
    if args.command == "status":
        return run_status(banner=args.banner, as_json=args.as_json)
    if args.command == "reserve":
        return run_reserve(args.action, name=args.name, token=args.token, until=args.until, hours=args.hours,
                           gpus=args.gpus, pid=args.pid, operator=args.operator, by=args.by, reason=args.reason)
    if args.command == "dataset":
        return run_dataset_index(Path(args.root), out=Path(args.out) if args.out else None,
                                 exclusions=Path(args.exclusions) if args.exclusions else None)
    if args.command == "fetch":
        return run_fetch(args.run, config_path=Path(args.config) if args.config else None)
    parser.print_help()
    return 1


def entry() -> int:
    """Console-script entry point: `pai ... | head` must not print a traceback."""
    import os

    try:
        code = main()
        sys.stdout.flush()
        return code
    except BrokenPipeError:
        # Point stdout at devnull so the interpreter's final flush stays quiet.
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    raise SystemExit(entry())
