"""CI execution timings from the GitHub Actions REST API (stdlib only, Python 3.12+).

Lists a workflow's runs created in a window, fetches every job of every attempt, caches the raw
JSON on disk and reports, per job name, per runner class, per run attempt and per UTC day:
execution minutes, queue-wait minutes, job-limit timeouts, runner-minutes, hosted billable
minutes and the wait of gate-result behind the jobs it needs.

    python ci_timings.py --since 2026-12-04T00:00:00Z --cache-dir .cache/ci \
        --json-out ci.json --md-out ci.md [--until ...] [--workflow ci.yml] [--refresh-incomplete]
    python ci_timings.py --since ... --json-out after.json --md-out after.md --compare before.json
    python ci_timings.py --since ... --baseline-out docs/reports/ops/ci-baseline-<window>.json

Definitions (kept in one place so the numbers can be re-derived):
  started job      a runner picked the job up: runner_name is set and started_at is not null.
                   A job cancelled while still queued has runner_name "" and started_at equal to
                   created_at; it is counted as "never started", never as a zero queue wait.
  execution min    completed_at - started_at of a started job.
  queue-wait min   started_at - created_at of a started job. A job that needs `changes` is created
                   when `changes` completes, so this is the wait for a runner, not for its needs.
  never started    cancelled (or failed) with no runner after waiting, or still queued at the end
                   of the window; its wait is completed_at (or the window's end) - created_at.
  not reached      cancelled with no runner within 6 seconds of its creation: GitHub creates the
                   remaining jobs of a cancelled run only to cancel them. Counted, never timed.
  gate-result      GitHub creates it when the jobs it needs are done (or when it is re-run), so its
                   wait is measured from the later of its created_at and the completion of the last
                   job it needs (changes, gate, e2e shards) to its start.
  nothing ran      an attempt whose `changes` job was skipped (a draft, or a PR not based on main):
                   only gate-result asks for a runner.
  load             for one job, the time-weighted mean number of other jobs of this workflow that
                   ran on the same runner class while it ran (other workflows are not seen).
  carried over     a job of a re-run attempt that repeats an earlier attempt's job unchanged
                   (same name, started_at, completed_at); counted once.
  percentiles      linear interpolation between closest ranks (the "inclusive" method).
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_REPO = "owner/name"
# This project's own, for running this script by hand; the weekly report (weekly_care.py) needs none of them. Fill them
# from the test workflow: each job's timeout-minutes, the short jobs, the long ones, the job that waits for the others and
# what it waits for. Empty, only the parts about those jobs are missing.
CI_JOB_TIMEOUTS_MIN: dict[str, float] = {}
LIGHT_JOBS: tuple[str, ...] = ()
HEAVY_JOBS: tuple[str, ...] = ()
FINAL_JOB = ""
FINAL_NEEDS: tuple[str, ...] = ()
# what --compare reads from an earlier run: --baseline-out writes these keys alone, small enough to commit
BASELINE_KEYS = ("meta", "jobs", "waits_by_day", "runner_min_by_outcome", "attempt_stats", "hosted", "timeouts")
RUNNER_CLASSES = ("a2", "aws", "a1", "hosted", "other")
GREEN, RED = ("success",), ("failure", "timed_out", "startup_failure")
NOT_REACHED_MAX_MIN = 0.1   # a job cancelled this soon after its creation never waited for a runner
LOAD_BUCKETS = ((0.25, "alone (under 0.25 others)"), (1.25, "one other (0.25 to 1.25)"), (float("inf"), "two or more (over 1.25)"))

# ---------------------------------------------------------------------------------------------
# Pure functions: parsing, classification, statistics
# ---------------------------------------------------------------------------------------------


def parse_ts(value: str | None) -> datetime | None:
    """An API timestamp ("2026-12-11T00:01:17Z") as an aware UTC datetime; None stays None."""
    if not value:
        return None
    return datetime.fromisoformat(value).astimezone(UTC)


def iso(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ") if value else None


def minutes_between(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return (end - start).total_seconds() / 60.0


def classify_runner(runner_name: str | None, runner_group_name: str | None = None,
                    labels: Iterable[str] | None = None) -> str:
    """a2 / aws / a1 / hosted / other for a runner; "none" when no runner took the job."""
    name = (runner_name or "").strip()
    if not name:
        return "none"
    low = name.lower()
    if (runner_group_name or "") == "GitHub Actions" or low.startswith(("github actions", "hosted agent")):
        return "hosted"
    if low.startswith("a2-"):
        return "a2"
    if low.startswith("aws-") or low == "ubuntu-1":
        return "aws"
    if low.startswith("vm-"):
        return "a1"
    if labels and "self-hosted" not in labels and any(str(x).startswith(("ubuntu-", "macos-", "windows-")) for x in labels):
        return "hosted"
    return "other"


_MATRIX = re.compile(r"^(?P<base>[^()]+?)\s*\((?P<arg>.*)\)\s*$")


def normalise_job_name(name: str) -> tuple[str, str]:
    """(key, base): "e2e (1/2)" -> ("e2e (1/2)", "e2e"); an unexpanded matrix name
    ("admin-dead-ui (${{ matrix.title }})", a job skipped before its matrix existed) -> (base, base)."""
    name = (name or "").strip()
    m = _MATRIX.match(name)
    if not m:
        return name, name
    base, arg = m.group("base").strip(), m.group("arg").strip()
    if "${{" in arg or not arg:
        return base, base
    return f"{base} ({arg})", base


def percentile(values: Iterable[float], pct: float) -> float | None:
    """Linear interpolation between closest ranks; None for no values."""
    data = sorted(values)
    if not data:
        return None
    if len(data) == 1:
        return data[0]
    k = (len(data) - 1) * pct / 100.0
    lo = math.floor(k)
    hi = min(lo + 1, len(data) - 1)
    return data[lo] + (data[hi] - data[lo]) * (k - lo)


def _r(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value, digits)


def summarise(values: Iterable[float]) -> dict[str, Any]:
    """n, min, p50, p90, max, mean and sum of a list of minutes (None but n and sum when empty)."""
    data = [v for v in values if v is not None]
    if not data:
        return {"n": 0, "min": None, "p50": None, "p90": None, "max": None, "mean": None, "sum": 0.0}
    return {"n": len(data), "min": _r(min(data)), "p50": _r(percentile(data, 50)), "p90": _r(percentile(data, 90)),
            "max": _r(max(data)), "mean": _r(sum(data) / len(data)), "sum": _r(sum(data))}


def split_by_utc_day(start: datetime, end: datetime) -> dict[str, float]:
    """Minutes of [start, end) that fall in each UTC day, keyed "YYYY-MM-DD"."""
    out: dict[str, float] = {}
    cur = start
    while cur < end:
        nxt = datetime(cur.year, cur.month, cur.day, tzinfo=UTC) + timedelta(days=1)
        stop = min(nxt, end)
        out[cur.strftime("%Y-%m-%d")] = out.get(cur.strftime("%Y-%m-%d"), 0.0) + (stop - cur).total_seconds() / 60.0
        cur = stop
    return out


def billable_minutes(exec_min: float | None) -> int:
    """GitHub bills each hosted job rounded up to a whole minute."""
    if exec_min is None:
        return 0
    return max(1, math.ceil(exec_min - 1e-9))


def job_record(job: dict[str, Any], run: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    """One flat record per job. Skipped jobs, queued jobs and jobs with null timestamps get no
    exec_min / queue_min, so they cannot distort the statistics."""
    key, base = normalise_job_name(job.get("name") or "")
    created, started, completed = (parse_ts(job.get(k)) for k in ("created_at", "started_at", "completed_at"))
    status, conclusion = job.get("status"), job.get("conclusion")
    runner = (job.get("runner_name") or "").strip()
    did_start = bool(runner) and started is not None and conclusion != "skipped"
    exec_min = queue_min = waited_unstarted = None
    not_reached = False
    running = did_start and completed is None
    if did_start:
        queue_min = minutes_between(created, started)
        if queue_min is not None and queue_min < 0:
            queue_min = 0.0
        end = completed or (now if running else None)
        exec_min = minutes_between(started, end)
        if exec_min is not None and exec_min < 0:
            exec_min = None
    elif conclusion in ("cancelled", "failure", "timed_out") and created and completed and completed >= created:
        waited_unstarted = minutes_between(created, completed)
        if waited_unstarted is not None and waited_unstarted < NOT_REACHED_MAX_MIN:
            waited_unstarted, not_reached = None, True
    elif conclusion in ("cancelled", "failure", "timed_out"):
        not_reached = True
    elif status in ("queued", "waiting", "pending", "requested") and created and now:
        waited_unstarted = max(0.0, minutes_between(created, now) or 0.0)
    return {
        "run_id": job.get("run_id") or run.get("id"), "run_number": run.get("run_number"),
        "attempt": job.get("run_attempt") or 1, "job_id": job.get("id"),
        "name": job.get("name"), "key": key, "base": base,
        "status": status, "conclusion": conclusion or (status if status != "completed" else "unknown"),
        "created": created, "started": started if did_start else None, "completed": completed,
        "runner": runner or None,
        "runner_class": classify_runner(runner, job.get("runner_group_name"), job.get("labels")) if did_start else "none",
        "labels": list(job.get("labels") or []),
        "branch": job.get("head_branch") or run.get("head_branch"), "event": run.get("event"),
        "url": job.get("html_url"),
        "did_start": did_start, "running": running,
        "exec_min": exec_min, "queue_min": queue_min, "waited_unstarted_min": waited_unstarted,
        "not_reached": not_reached, "carried_over": False, "load": None,
        "steps": job.get("steps") or [],
    }


def mark_carried_over(records: list[dict[str, Any]]) -> None:
    """A re-run of failed jobs copies the other jobs into the new attempt unchanged: flag the copies."""
    seen: dict[tuple, int] = {}
    for rec in sorted(records, key=lambda r: (r["run_id"], r["attempt"])):
        if not rec["did_start"] or rec["completed"] is None:
            continue
        sig = (rec["run_id"], rec["name"], rec["started"], rec["completed"], rec["runner"])
        if sig in seen and seen[sig] < rec["attempt"]:
            rec["carried_over"] = True
        else:
            seen.setdefault(sig, rec["attempt"])


def _conclusion_bucket(conclusion: str) -> str:
    return conclusion if conclusion in ("success", "failure", "cancelled", "skipped") else "other"


def summarise_group(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts by conclusion, execution minutes of successful jobs, queue wait of started jobs."""
    counts = {"success": 0, "failure": 0, "cancelled": 0, "skipped": 0, "other": 0}
    for rec in records:
        counts[_conclusion_bucket(rec["conclusion"])] += 1
    ok = [r["exec_min"] for r in records if r["conclusion"] == "success" and r["did_start"] and not r["running"]]
    started = [r["queue_min"] for r in records if r["did_start"]]
    unstarted = [r["waited_unstarted_min"] for r in records if r["waited_unstarted_min"] is not None]
    return {"n": len(records), "counts": counts, "exec_success": summarise(ok),
            "queue_started": summarise(started), "never_started": summarise(unstarted),
            "not_reached": sum(1 for r in records if r["not_reached"])}


def summarise_jobs(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Per job key, plus a "<base> (any)" roll-up for every job that has matrix variants."""
    live = [r for r in records if not r["carried_over"]]
    by_key: dict[str, list] = defaultdict(list)
    by_base: dict[str, list] = defaultdict(list)
    for rec in live:
        by_key[rec["key"]].append(rec)
        by_base[rec["base"]].append(rec)
    out = {key: summarise_group(recs) for key, recs in by_key.items()}
    for base, recs in by_base.items():
        if any(r["key"] != base for r in recs):
            out[f"{base} (any)"] = summarise_group(recs)
    return dict(sorted(out.items()))


def summarise_jobs_by_class(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The same per job base (matrix shards rolled up), split by the runner class that ran it."""
    groups: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for rec in records:
        if rec["carried_over"] or not rec["did_start"]:
            continue
        groups[rec["base"]][rec["runner_class"]].append(rec)
    return {base: {cls: summarise_group(recs) for cls, recs in sorted(by_cls.items())}
            for base, by_cls in sorted(groups.items())}


def find_timeouts(records: list[dict[str, Any]], limits: dict[str, float], fraction: float = 0.95) -> list[dict[str, Any]]:
    """Jobs cancelled or failed whose execution reached `fraction` of their job limit."""
    out = []
    for rec in records:
        limit = limits.get(rec["base"])
        if (limit and not rec["carried_over"] and rec["did_start"] and not rec["running"]
                and rec["conclusion"] in ("cancelled", "failure", "timed_out")
                and rec["exec_min"] is not None and rec["exec_min"] >= fraction * limit):
            out.append({"job": rec["key"], "limit_min": limit, "exec_min": _r(rec["exec_min"]),
                        "hit_limit": rec["exec_min"] >= limit, "conclusion": rec["conclusion"], "run_id": rec["run_id"], "attempt": rec["attempt"],
                        "job_id": rec["job_id"], "runner": rec["runner"], "runner_class": rec["runner_class"],
                        "branch": rec["branch"], "started": iso(rec["started"]), "load": _r(rec["load"], 2),
                        "url": rec["url"]})
    return sorted(out, key=lambda t: t["started"] or "")


def derive_result(jobs: list[dict[str, Any]]) -> str:
    """An attempt's result from its jobs, for attempts whose own record was not fetched."""
    concl = {r["conclusion"] for r in jobs}
    if any(r["status"] != "completed" for r in jobs):
        return "in_progress"
    for value in ("failure", "timed_out", "cancelled"):
        if value in concl:
            return "failure" if value == "timed_out" else value
    return "success" if "success" in concl else "skipped"


def nothing_ran(jobs: list[dict[str, Any]]) -> bool:
    """`changes` was skipped (a draft, or a PR not based on main): at most gate-result asks for a runner."""
    changes = [r for r in jobs if r["base"] == "changes"]
    return bool(changes) and all(r["conclusion"] == "skipped" for r in changes)


def summarise_attempts(runs: list[dict[str, Any]], records: list[dict[str, Any]],
                       attempts_meta: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Per run attempt: wall clock from creation to the last job completion, runner-minutes, result."""
    attempts_meta = attempts_meta or {}
    by_attempt: dict[tuple, list] = defaultdict(list)
    for rec in records:
        by_attempt[(rec["run_id"], rec["attempt"])].append(rec)
    out = []
    for run in runs:
        run_created = parse_ts(run.get("created_at"))
        final = run.get("run_attempt") or 1
        for (run_id, attempt), jobs in sorted(by_attempt.items()):
            if run_id != run["id"]:
                continue
            meta = (attempts_meta.get(str(run_id)) or {}).get(str(attempt)) or {}
            if attempt == final:
                result = run.get("conclusion") or run.get("status") or "unknown"
                attempt_created = parse_ts(run.get("run_started_at")) if final > 1 else run_created
            else:
                result = meta.get("conclusion") or derive_result(jobs)
                attempt_created = parse_ts(meta.get("run_started_at")) if attempt > 1 else run_created
            created_jobs = [r["created"] for r in jobs if r["created"]]
            attempt_created = attempt_created or (min(created_jobs) if created_jobs else run_created)
            done = all(r["status"] == "completed" for r in jobs)
            ends = [r["completed"] for r in jobs if r["completed"] and r["conclusion"] != "skipped"]
            last = max(ends) if (done and ends) else None
            own = [r for r in jobs if not r["carried_over"]]
            runner_min = sum(r["exec_min"] or 0.0 for r in own if r["did_start"])
            out.append({
                "run_id": run_id, "run_number": run.get("run_number"), "attempt": attempt, "final_attempt": attempt == final,
                "event": run.get("event"), "branch": run.get("head_branch"), "result": result,
                "run_created": iso(run_created), "attempt_created": iso(attempt_created), "last_job_completed": iso(last),
                "wall_min": _r(minutes_between(attempt_created, last)),
                "wall_from_run_creation_min": _r(minutes_between(run_created, last)),
                "runner_min": _r(runner_min),
                "jobs_started": sum(1 for r in own if r["did_start"]),
                "heavy": any(r["did_start"] and r["base"] in HEAVY_JOBS for r in own),
                "nothing_ran": nothing_ran(jobs),
            })
    return out


def result_bucket(result: str | None) -> str:
    if result in GREEN:
        return "green"
    if result in RED:
        return "red"
    if result == "cancelled":
        return "cancelled"
    return "other"


def summarise_days(runs: list[dict[str, Any]], records: list[dict[str, Any]], attempts: list[dict[str, Any]],
                   days: list[str], now: datetime) -> dict[str, dict[str, Any]]:
    """Per UTC day: runs created and their final result, runner-minutes by class (a job's minutes
    are split across the days it ran in), hosted billable minutes, median hours creation -> green."""
    out = {d: {"runs_created": 0, "green": 0, "red": 0, "red_nothing_ran": 0, "cancelled": 0, "other": 0,
               "runner_min": {c: 0.0 for c in RUNNER_CLASSES}, "runner_min_by_runner": {},
               "hosted_billable_min": 0, "hours_to_green": []} for d in days}
    final_wall = {a["run_id"]: a for a in attempts if a["final_attempt"]}
    for run in runs:
        day = (run.get("created_at") or "")[:10]
        if day not in out:
            continue
        out[day]["runs_created"] += 1
        bucket = result_bucket(run.get("conclusion"))
        out[day][bucket] += 1
        att = final_wall.get(run["id"])
        if bucket == "red" and att and att["nothing_ran"]:
            out[day]["red_nothing_ran"] += 1
        if bucket == "green" and att and att["wall_from_run_creation_min"] is not None:
            out[day]["hours_to_green"].append(att["wall_from_run_creation_min"] / 60.0)
    for rec in records:
        if rec["carried_over"] or not rec["did_start"]:
            continue
        end = rec["completed"] or now
        if end <= rec["started"]:
            continue
        for day, mins in split_by_utc_day(rec["started"], end).items():
            if day in out:
                out[day]["runner_min"][rec["runner_class"]] = out[day]["runner_min"].get(rec["runner_class"], 0.0) + mins
                by_runner = out[day]["runner_min_by_runner"]
                name = "GitHub-hosted" if rec["runner_class"] == "hosted" else rec["runner"]
                by_runner[name] = by_runner.get(name, 0.0) + mins
        if rec["runner_class"] == "hosted" and not rec["running"]:
            day = rec["started"].strftime("%Y-%m-%d")
            if day in out:
                out[day]["hosted_billable_min"] += billable_minutes(rec["exec_min"])
    for day, row in out.items():
        hours = row.pop("hours_to_green")
        row["green_with_time"] = len(hours)
        row["median_hours_to_green"] = _r(percentile(hours, 50), 2)
        row["p90_hours_to_green"] = _r(percentile(hours, 90), 2)
        row["runner_min"] = {k: _r(v) for k, v in row["runner_min"].items()}
        row["runner_min_by_runner"] = {k: _r(v) for k, v in sorted(row["runner_min_by_runner"].items())}
        row["runner_min_total"] = _r(sum(row["runner_min"].values()))
    return out


def final_gate_waits(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per run attempt: minutes from the moment gate-result could run to its START. That moment is the
    later of its created_at and the completion of the last job it needs (changes, the gate and its parts,
    e2e shards). kind: "heavy" (one of those ran in this attempt), "light" (they were skipped), "nothing ran" (`changes`
    skipped: a draft or a PR not based on main)."""
    by_attempt: dict[tuple, list] = defaultdict(list)
    for rec in records:
        by_attempt[(rec["run_id"], rec["attempt"])].append(rec)
    out = []
    for (run_id, attempt), jobs in sorted(by_attempt.items()):
        finals = [r for r in jobs if r["base"] == FINAL_JOB and not r["carried_over"] and not r["not_reached"] and r["created"]]
        if not finals or any(r["base"] in FINAL_NEEDS and r["status"] != "completed" for r in jobs):
            continue
        final = finals[0]
        needs = [r for r in jobs if r["base"] in FINAL_NEEDS and r["did_start"] and r["completed"]]
        ready = max([final["created"]] + [r["completed"] for r in needs])
        if nothing_ran(jobs):
            kind = "nothing ran"
        elif any(r["base"] in HEAVY_JOBS and not r["carried_over"] for r in needs):
            kind = "heavy"
        else:
            kind = "light"
        end = final["started"] if final["did_start"] else (final["completed"] if final["status"] == "completed" else None)
        wait = minutes_between(ready, end)
        out.append({"run_id": run_id, "attempt": attempt, "job_id": final["job_id"], "ready": iso(ready),
                    "day": ready.strftime("%Y-%m-%d"), "kind": kind, "runner": final["runner"],
                    "conclusion": final["conclusion"], "branch": final["branch"], "started": final["did_start"],
                    "wait_min": _r(max(0.0, wait), 2) if wait is not None else None})
    return out


def summarise_waits_by_day(records: list[dict[str, Any]], waits: list[dict[str, Any]], days: list[str]) -> dict[str, Any]:
    """Per UTC day: gate-result's wait after its needs, and the queue wait of the light and heavy jobs."""
    out = {}
    live = [r for r in records if not r["carried_over"]]
    for day in days + ["all"]:
        def in_day(value: str | None, day: str = day) -> bool:
            return day == "all" or value == day
        started = [w for w in waits if w["started"] and in_day(w["day"])]
        row = {
            "gate_result_wait": summarise(w["wait_min"] for w in started),
            "gate_result_wait_after_heavy": summarise(w["wait_min"] for w in started if w["kind"] == "heavy"),
            "gate_result_wait_light_only": summarise(w["wait_min"] for w in started if w["kind"] == "light"),
            "gate_result_wait_nothing_ran": summarise(w["wait_min"] for w in started if w["kind"] == "nothing ran"),
            "gate_result_never_started": summarise(w["wait_min"] for w in waits
                                                   if not w["started"] and w["wait_min"] is not None and in_day(w["day"])),
        }
        for label, names in (("light", LIGHT_JOBS), ("heavy", HEAVY_JOBS)):
            jobs = [r for r in live if r["base"] in names and r["created"] and in_day(r["created"].strftime("%Y-%m-%d"))]
            row[f"{label}_jobs_queue"] = summarise(r["queue_min"] for r in jobs if r["did_start"])
            row[f"{label}_jobs_never_started"] = summarise(r["waited_unstarted_min"] for r in jobs
                                                           if r["waited_unstarted_min"] is not None)
        row["queue_by_light_job"] = {}
        for name in LIGHT_JOBS:
            jobs = [r for r in live if r["base"] == name and r["created"] and in_day(r["created"].strftime("%Y-%m-%d"))]
            row["queue_by_light_job"][name] = summarise(r["queue_min"] for r in jobs if r["did_start"])
        out[day] = row
    return out


def add_load(records: list[dict[str, Any]], bases: Iterable[str] = HEAVY_JOBS) -> None:
    """Set rec["load"] on the finished jobs named in `bases`: the time-weighted mean number of other jobs
    that ran on the same runner class while the job ran."""
    by_class: dict[str, list] = defaultdict(list)
    for rec in records:
        if rec["did_start"] and not rec["carried_over"] and rec["exec_min"]:
            by_class[rec["runner_class"]].append((rec["started"], rec["started"] + timedelta(minutes=rec["exec_min"]), rec["job_id"]))
    for rec in records:
        if rec["base"] not in bases or not rec["did_start"] or rec["carried_over"] or rec["running"] or not rec["exec_min"]:
            continue
        start, end = rec["started"], rec["completed"]
        overlap = 0.0
        for o_start, o_end, o_id in by_class[rec["runner_class"]]:
            if o_id != rec["job_id"] and o_start < end and o_end > start:
                overlap += (min(end, o_end) - max(start, o_start)).total_seconds() / 60.0
        rec["load"] = overlap / rec["exec_min"]


def load_bucket(load: float) -> str:
    return next(label for limit, label in LOAD_BUCKETS if load < limit)


def summarise_exec_by_load(records: list[dict[str, Any]], bases: Iterable[str] = ("gate", "e2e")) -> list[dict[str, Any]]:
    """Execution minutes of successful jobs by runner class and by how loaded that class was."""
    groups: dict[tuple, list] = defaultdict(list)
    for rec in records:
        if rec["base"] in bases and rec["conclusion"] == "success" and rec["load"] is not None:
            groups[(rec["base"], rec["runner_class"], load_bucket(rec["load"]))].append(rec["exec_min"])
    order = [label for _, label in LOAD_BUCKETS]
    return [{"job": job, "runner_class": cls, "load": bucket, **summarise(vals)}
            for (job, cls, bucket), vals in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], order.index(kv[0][2])))]


def summarise_exec_by_day(records: list[dict[str, Any]], days: list[str], bases: Iterable[str] = HEAVY_JOBS) -> dict[str, Any]:
    """Execution minutes of successful jobs per job base and the UTC day they started in."""
    out: dict[str, Any] = {}
    for base in bases:
        ok = [r for r in records if r["base"] == base and r["conclusion"] == "success" and r["did_start"]
              and not r["carried_over"] and not r["running"]]
        out[base] = {day: summarise(r["exec_min"] for r in ok if r["started"].strftime("%Y-%m-%d") == day) for day in days}
    return out


def summarise_spend(records: list[dict[str, Any]], limits: dict[str, float], now: datetime) -> dict[str, Any]:
    """Runner-minutes by how the job ended: success, failure, cancelled at its job limit (a timeout),
    cancelled earlier (superseded or stopped by hand), still running. Per job base and in total."""
    kinds = ("success", "failure", "cancelled at limit", "cancelled earlier", "running")
    out: dict[str, dict[str, float]] = defaultdict(lambda: {k: 0.0 for k in kinds})
    for rec in records:
        if rec["carried_over"] or not rec["did_start"] or rec["exec_min"] is None:
            continue
        limit = limits.get(rec["base"])
        if rec["running"]:
            kind = "running"
        elif rec["conclusion"] == "success":
            kind = "success"
        elif rec["conclusion"] == "cancelled":
            kind = "cancelled at limit" if limit and rec["exec_min"] >= limit else "cancelled earlier"
        else:
            kind = "failure"
        out[rec["base"]][kind] += rec["exec_min"]
        out["total"][kind] += rec["exec_min"]
    return {base: {**{k: _r(v) for k, v in row.items()}, "all": _r(sum(row.values()))} for base, row in sorted(out.items())}


def summarise_steps(records: list[dict[str, Any]], base: str) -> list[dict[str, Any]]:
    """Step durations (minutes) of the successful jobs of one job name, largest median first."""
    durations: dict[str, list[float]] = defaultdict(list)
    for rec in records:
        if rec["base"] != base or rec["conclusion"] != "success" or rec["carried_over"] or not rec["did_start"]:
            continue
        for step in rec["steps"]:
            if step.get("conclusion") != "success":
                continue
            mins = minutes_between(parse_ts(step.get("started_at")), parse_ts(step.get("completed_at")))
            if mins is not None and mins >= 0:
                durations[step.get("name") or "?"].append(mins)
    rows = [{"step": name, **summarise(vals)} for name, vals in durations.items()]
    return sorted(rows, key=lambda r: -(r["p50"] or 0.0))


def summarise_labels(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """How many jobs of each base name asked for each label set (which pool the job queued in)."""
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for rec in records:
        if rec["carried_over"] or rec["conclusion"] == "skipped":
            continue
        out[rec["base"]]["+".join(rec["labels"]) or "(none)"] += 1
    return {k: dict(sorted(v.items())) for k, v in sorted(out.items())}


def analyse(runs: list[dict[str, Any]], jobs_by_run: dict[str, list[dict[str, Any]]],
            attempts_meta: dict[str, dict[str, Any]] | None, *, since: datetime, until: datetime,
            job_limits: dict[str, float], timeout_fraction: float = 0.95, steps_for: str = "gate",
            workflow: str = "ci.yml", repo: str = DEFAULT_REPO) -> dict[str, Any]:
    """Everything the report needs, from raw run and job JSON (no network)."""
    records: list[dict[str, Any]] = []
    for run in runs:
        for job in jobs_by_run.get(str(run["id"]), []):
            records.append(job_record(job, run, now=until))
    mark_carried_over(records)
    add_load(records)
    days = []
    cur = datetime(since.year, since.month, since.day, tzinfo=UTC)
    while cur <= until:
        days.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    attempts = summarise_attempts(runs, records, attempts_meta)
    waits = final_gate_waits(records)
    live = [r for r in records if not r["carried_over"]]
    run_results: dict[str, int] = defaultdict(int)
    for run in runs:
        run_results[run.get("conclusion") or run.get("status") or "unknown"] += 1
    finished = [a for a in attempts if a["wall_min"] is not None]
    hosted = [r for r in live if r["runner_class"] == "hosted" and not r["running"] and r["exec_min"] is not None]
    return {
        "meta": {"repo": repo, "workflow": workflow, "since": iso(since), "until": iso(until),
                 "generated_at": iso(datetime.now(UTC)), "runs": len(runs), "attempts": len(attempts),
                 "jobs": len(live), "jobs_carried_over": len(records) - len(live),
                 "jobs_started": sum(1 for r in live if r["did_start"]),
                 "jobs_running_now": sum(1 for r in live if r["running"]),
                 "jobs_queued_now": sum(1 for r in live if r["status"] != "completed" and not r["did_start"]),
                 "run_results": dict(sorted(run_results.items())),
                 "job_limits_min": job_limits, "timeout_fraction": timeout_fraction},
        "jobs": summarise_jobs(records),
        "jobs_by_runner_class": summarise_jobs_by_class(records),
        "requested_labels": summarise_labels(records),
        "runner_min_by_outcome": summarise_spend(records, job_limits, until),
        "exec_by_load": summarise_exec_by_load(records),
        "exec_by_day": summarise_exec_by_day(records, days),
        "timeouts": find_timeouts(records, job_limits, timeout_fraction),
        "days": summarise_days(runs, records, attempts, days, until),
        "waits_by_day": summarise_waits_by_day(records, waits, days),
        "attempt_stats": {
            "wall_min_by_result": {b: summarise(a["wall_min"] for a in finished if result_bucket(a["result"]) == b)
                                   for b in ("green", "red", "cancelled", "other")},
            "wall_min_green_heavy": summarise(a["wall_min"] for a in finished if a["result"] == "success" and a["heavy"]),
            "wall_min_green_light_only": summarise(a["wall_min"] for a in finished if a["result"] == "success" and not a["heavy"]),
            "runner_min_by_result": {b: summarise(a["runner_min"] for a in attempts if result_bucket(a["result"]) == b)
                                     for b in ("green", "red", "cancelled", "other")},
            "hours_to_green": summarise(a["wall_from_run_creation_min"] / 60.0 for a in finished
                                        if a["final_attempt"] and a["result"] == "success"),
            "nothing_ran": sum(1 for a in attempts if a["nothing_ran"]),
            "red_nothing_ran": sum(1 for a in attempts if a["nothing_ran"] and result_bucket(a["result"]) == "red"),
        },
        "hosted": {"jobs": len(hosted), "exec_min": _r(sum(r["exec_min"] for r in hosted)),
                   "billable_min": sum(billable_minutes(r["exec_min"]) for r in hosted),
                   "labels": sorted({"+".join(r["labels"]) for r in hosted})},
        "steps": {steps_for: summarise_steps(records, steps_for)} if steps_for else {},
        "final_gate_waits": waits,
        "attempts": attempts,
    }


def window_days(a: dict[str, Any]) -> float:
    return max((parse_ts(a["meta"]["until"]) - parse_ts(a["meta"]["since"])).total_seconds() / 86400.0, 1e-9)


def headline(a: dict[str, Any]) -> dict[str, float | None]:
    """The few numbers a before/after comparison is read by (rates are per day of the window)."""
    days = window_days(a)
    w = a["waits_by_day"]["all"]
    spend = a["runner_min_by_outcome"].get("total") or {}
    done = sum(v for k, v in a["meta"]["run_results"].items() if k in ("success", "failure", "cancelled"))
    gate_limit = a["meta"]["job_limits_min"].get("gate")
    out: dict[str, float | None] = {
        "runs per day": _r(a["meta"]["runs"] / days),
        "green runs, % of finished runs": _r(100.0 * a["meta"]["run_results"].get("success", 0) / done) if done else None,
        "hours from run creation to green, p50": a["attempt_stats"]["hours_to_green"]["p50"],
        "hours from run creation to green, p90": a["attempt_stats"]["hours_to_green"]["p90"],
        "light jobs queue wait, p50": w["light_jobs_queue"]["p50"], "light jobs queue wait, p90": w["light_jobs_queue"]["p90"],
        "heavy jobs queue wait, p50": w["heavy_jobs_queue"]["p50"], "heavy jobs queue wait, p90": w["heavy_jobs_queue"]["p90"],
        "gate-result wait after its needs, p50": w["gate_result_wait"]["p50"],
        "gate-result wait after its needs, p90": w["gate_result_wait"]["p90"],
        "gate-result wait after its needs, max": w["gate_result_wait"]["max"],
        "gate timeouts per day": _r(sum(1 for t in a["timeouts"] if t["hit_limit"] and t["job"] == "gate") / days, 2),
        "all job timeouts per day": _r(sum(1 for t in a["timeouts"] if t["hit_limit"]) / days, 2),
        "runner-minutes per day": _r((spend.get("all") or 0.0) / days),
        "runner-minutes in successful jobs, %": _r(100.0 * spend["success"] / spend["all"]) if spend.get("all") else None,
        "hosted billable minutes per day": _r(a["hosted"]["billable_min"] / days),
    }
    if gate_limit:
        out["gate limit, minutes"] = gate_limit
    return out


def compare(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Before and after, side by side: the headline numbers and each job's execution and queue wait."""
    hb, ha = headline(before), headline(after)
    rows = [{"metric": k, "before": hb.get(k), "after": ha.get(k)} for k in dict.fromkeys([*hb, *ha])]
    jobs = []
    for key in sorted({*before["jobs"], *after["jobs"]}):
        b, a = before["jobs"].get(key), after["jobs"].get(key)
        if not ((b and b["exec_success"]["n"]) or (a and a["exec_success"]["n"])):
            continue

        def pick(src: dict[str, Any] | None, group: str, field: str) -> Any:
            return src[group][field] if src else None
        jobs.append({"job": key, **{f"{group}_{field}_{side}": pick(src, group, field)
                                    for group in ("exec_success", "queue_started") for field in ("n", "p50", "p90", "max")
                                    for side, src in (("before", b), ("after", a))}})
    return {"before": {k: before["meta"][k] for k in ("since", "until", "runs")},
            "after": {k: after["meta"][k] for k in ("since", "until", "runs")}, "headline": rows, "jobs": jobs}


def baseline(a: dict[str, Any]) -> dict[str, Any]:
    """The part of a result that `compare` reads, for a "before" file kept in the repo."""
    return {key: a[key] for key in BASELINE_KEYS}


def render_compare(cmp: dict[str, Any]) -> str:
    def change(b: Any, a: Any) -> str:
        if b is None or a is None:
            return "–"
        return f"{a - b:+.1f}" + (f" ({100.0 * (a - b) / b:+.0f} %)" if b else "")
    out = ["", "## Before and after", "",
           (f"Before: runs created {cmp['before']['since']} to {cmp['before']['until']} ({cmp['before']['runs']} runs). "
           f"After: {cmp['after']['since']} to {cmp['after']['until']} ({cmp['after']['runs']} runs)."), "",
           _table(["metric", "before", "after", "change"],
                  [[r["metric"], r["before"], r["after"], change(r["before"], r["after"])] for r in cmp["headline"]]), "",
           _table(["job", "exec n", "exec p50", "exec p90", "exec max", "queue p50", "queue p90", "queue max"],
                  [[j["job"], f"{j['exec_success_n_before'] or 0} -> {j['exec_success_n_after'] or 0}",
                    *[f"{_f(j[f'{g}_{f}_before'])} -> {_f(j[f'{g}_{f}_after'])}"
                      for g, f in (("exec_success", "p50"), ("exec_success", "p90"), ("exec_success", "max"),
                                   ("queue_started", "p50"), ("queue_started", "p90"), ("queue_started", "max"))]]
                   for j in cmp["jobs"]]), ""]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------------------------


def _f(value: Any) -> str:
    if value is None:
        return "–"
    if isinstance(value, float):
        return f"{value:.1f}"
    return str(value)


def _table(header: list[str], rows: list[list[Any]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(_f(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def _triple(s: dict[str, Any]) -> list[Any]:
    return [s["n"], s["p50"], s["p90"], s["max"]]


def render_markdown(a: dict[str, Any]) -> str:
    m = a["meta"]
    out = [f"# CI timings: {m['workflow']} ({m['repo']})", "",
           f"Runs created {m['since']} to {m['until']}; generated {m['generated_at']}. All times in minutes unless a column says hours.",
           "",
           f"- Runs: {m['runs']} ({', '.join(f'{k} {v}' for k, v in m['run_results'].items())}); attempts: {m['attempts']}",
           f"- Jobs: {m['jobs']} ({m['jobs_started']} got a runner; {m['jobs_running_now']} running and {m['jobs_queued_now']} queued at the end of the window; {m['jobs_carried_over']} re-run copies left out)",
           f"- Hosted jobs: {a['hosted']['jobs']}, billable minutes (each job rounded up): {a['hosted']['billable_min']}",
           "", "## Per job", "",
           ("Execution: successful jobs only. Queue wait: jobs a runner picked up (started_at - created_at). "
           "Never started: cancelled or failed with no runner after waiting, or still queued at the end of the window; "
           "their wait is not in the queue columns. Not reached: cancelled as soon as created (a cancelled run's remaining jobs)."), ""]
    rows = []
    for key, s in a["jobs"].items():
        c = s["counts"]
        rows.append([key, s["n"], c["success"], c["failure"], c["cancelled"], c["skipped"], c["other"],
                     s["exec_success"]["p50"], s["exec_success"]["p90"], s["exec_success"]["max"],
                     s["queue_started"]["n"], s["queue_started"]["p50"], s["queue_started"]["p90"], s["queue_started"]["max"],
                     s["never_started"]["n"], s["never_started"]["p50"], s["never_started"]["max"], s["not_reached"]])
    out.append(_table(["job", "n", "ok", "fail", "canc", "skip", "other", "exec p50", "exec p90", "exec max",
                       "queued n", "queue p50", "queue p90", "queue max", "never started n", "their wait p50", "max",
                       "not reached"], rows))
    out += ["", "## Per job and runner class", ""]
    rows = []
    for base, by_cls in a["jobs_by_runner_class"].items():
        for cls, s in by_cls.items():
            c = s["counts"]
            rows.append([base, cls, s["n"], c["success"], c["failure"], c["cancelled"], s["exec_success"]["min"],
                         *_triple(s["exec_success"])[1:], *_triple(s["queue_started"])[1:]])
    out.append(_table(["job", "class", "started", "ok", "fail", "canc", "exec min", "exec p50", "exec p90", "exec max",
                       "queue p50", "queue p90", "queue max"], rows))
    at_limit = sum(1 for t in a["timeouts"] if t["hit_limit"])
    out += ["", (f"## Timeouts (cancelled or failed at {int(m['timeout_fraction'] * 100)} % of the job limit or more): "
                f"{len(a['timeouts'])}, of which {at_limit} reached the limit"), ""]
    if a["timeouts"]:
        by_job: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for t in a["timeouts"]:
            by_job[t["job"].split(" (")[0]][0] += 1
            by_job[t["job"].split(" (")[0]][1] += 1 if t["hit_limit"] else 0
        out += ["By job: " + "; ".join(f"{job} {n} ({hit} at the limit)" for job, (n, hit) in sorted(by_job.items())) + ".", ""]
        out.append(_table(["job", "limit", "exec", "at limit", "conclusion", "run id", "attempt", "job id", "runner", "load",
                           "branch", "started"],
                          [[t["job"], t["limit_min"], t["exec_min"], "yes" if t["hit_limit"] else "no", t["conclusion"], t["run_id"],
                            t["attempt"], t["job_id"], t["runner"], f"{t['load']:.2f}" if t["load"] is not None else None,
                            t["branch"], t["started"]] for t in a["timeouts"]]))
        out += ["", "Load: the mean number of other jobs of this workflow on the same runner class while the job ran."]
    else:
        out.append("None.")
    out += ["", "## Per UTC day", "",
            ("Runs by creation day and final result; \"nothing ran\": red runs whose `changes` job was skipped (a draft's "
            "gate-result); runner-minutes by the day the job ran in (split at midnight); hours to green: run creation to the "
            "last job of the green attempt."), ""]
    rows = []
    for day, d in a["days"].items():
        rm = d["runner_min"]
        rows.append([day, d["runs_created"], d["green"], d["red"], d["red_nothing_ran"], d["cancelled"], d["other"], rm.get("a2"), rm.get("aws"),
                     rm.get("a1"), rm.get("hosted"), rm.get("other"), d["runner_min_total"], d["hosted_billable_min"],
                     d["median_hours_to_green"], d["p90_hours_to_green"]])
    out.append(_table(["day", "runs", "green", "red", "of which nothing ran", "cancelled", "other", "a2 min", "aws min", "a1 min", "hosted min",
                       "other min", "total min", "hosted billable", "median h to green", "p90 h"], rows))
    runners = sorted({r for d in a["days"].values() for r in d["runner_min_by_runner"]})
    if runners:
        out += ["", "Runner-minutes per runner and day (1,440 is a runner busy all day):", ""]
        out.append(_table(["day", *runners], [[day, *[d["runner_min_by_runner"].get(r, 0.0) for r in runners]]
                                              for day, d in a["days"].items()]))
    out += ["", "## Short jobs behind long jobs", "",
            ("gate-result wait: from the moment it could run (the later of its creation and the completion of the last job it "
            "needs: changes, gate, e2e shards) to its start. \"after heavy\": gate or e2e ran in that attempt; \"light only\": "
            "they were skipped; \"nothing ran\": `changes` was skipped (a draft or a PR not based on main), so gate-result is "
            "the run's only job. The job itself takes about 5 seconds."), ""]
    rows = []
    for day, w in a["waits_by_day"].items():
        rows.append([day, *_triple(w["gate_result_wait"]), *_triple(w["gate_result_wait_after_heavy"]),
                     *_triple(w["gate_result_wait_light_only"]), *_triple(w["gate_result_wait_nothing_ran"]),
                     w["gate_result_never_started"]["n"], w["gate_result_never_started"]["p50"]])
    out.append(_table(["day", "n", "p50", "p90", "max", "after heavy n", "p50", "p90", "max", "light only n", "p50", "p90",
                       "max", "nothing ran n", "p50", "p90", "max", "never started n", "their wait p50"], rows))
    out += ["", "Queue wait of the light jobs (changes, light, security, status) and the heavy jobs (gate, e2e, admin, admin-dead-ui), by the day the job was created:", ""]
    rows = []
    for day, w in a["waits_by_day"].items():
        rows.append([day, *_triple(w["light_jobs_queue"]), w["light_jobs_never_started"]["n"],
                     w["light_jobs_never_started"]["p50"], *_triple(w["heavy_jobs_queue"]), w["heavy_jobs_never_started"]["n"]])
    out.append(_table(["day", "light n", "p50", "p90", "max", "light never started n", "their wait p50", "heavy n", "p50",
                       "p90", "max", "heavy never started n"], rows))
    rows = []
    for day, w in a["waits_by_day"].items():
        rows.append([day, *[v for name in LIGHT_JOBS for v in _triple(w["queue_by_light_job"][name])]])
    out += ["", "Per light job:", "",
            _table(["day", *[h for name in LIGHT_JOBS for h in (f"{name} n", "p50", "p90", "max")]], rows)]
    st = a["attempt_stats"]
    out += ["", "## Run attempts", "", "Wall clock: attempt creation to its last job's completion (finished attempts).", ""]
    rows = [[b, *_triple(st["wall_min_by_result"][b]), st["runner_min_by_result"][b]["p50"], st["runner_min_by_result"][b]["sum"]]
            for b in ("green", "red", "cancelled", "other")]
    rows.append(["green, gate or e2e ran", *_triple(st["wall_min_green_heavy"]), None, None])
    rows.append(["green, light jobs only", *_triple(st["wall_min_green_light_only"]), None, None])
    out.append(_table(["result", "n", "wall p50", "wall p90", "wall max", "runner-min p50", "runner-min sum"], rows))
    out += ["", (f"Attempts in which nothing ran but gate-result (`changes` skipped): {st['nothing_ran']}, "
                f"of which red: {st['red_nothing_ran']}.")]
    slow = sorted((x for x in a["attempts"] if x["wall_min"] is not None), key=lambda x: -x["wall_min"])[:10]
    out += ["", "Ten longest attempts:", "",
            _table(["run id", "attempt", "result", "branch", "created", "wall min", "runner min"],
                   [[x["run_id"], x["attempt"], x["result"], x["branch"], x["attempt_created"], x["wall_min"], x["runner_min"]]
                    for x in slow])]
    spend = a["runner_min_by_outcome"]
    if spend:
        kinds = ("success", "failure", "cancelled at limit", "cancelled earlier", "running", "all")
        total = spend["total"]["all"] or 1.0
        out += ["", "## Runner-minutes by how the job ended", "",
                _table(["job", *kinds, "share of all"],
                       [[base, *[row[k] for k in kinds], f"{100 * row['all'] / total:.1f} %"] for base, row in spend.items()])]
    out += ["", "## Execution of successful gate and e2e jobs by load", "",
            ("Load: the mean number of other jobs of this workflow running on the same runner class while the job ran "
            "(jobs of other workflows and anything else on the machine are not seen)."), "",
            _table(["job", "class", "load", "n", "p50", "p90", "max"],
                   [[x["job"], x["runner_class"], x["load"], x["n"], x["p50"], x["p90"], x["max"]] for x in a["exec_by_load"]])]
    out += ["", "## Execution of successful heavy jobs by the day they started", "",
            _table(["day", *[h for base in a["exec_by_day"] for h in (f"{base} n", "p50", "p90", "max")]],
                   [[day, *[v for base in a["exec_by_day"] for v in _triple(a["exec_by_day"][base][day])]]
                    for day in a["days"]])]
    for base, steps in a["steps"].items():
        if steps:
            out += ["", f"## Steps of successful `{base}` jobs", "",
                    _table(["step", "n", "p50", "p90", "max"], [[s["step"][:90], s["n"], s["p50"], s["p90"], s["max"]]
                                                               for s in steps if (s["p90"] or 0) >= 0.5])]
    out += ["", "## Labels the jobs asked for", "",
            _table(["job", "labels", "jobs"], [[base, labels, n] for base, by in a["requested_labels"].items()
                                               for labels, n in by.items()]), ""]
    return "\n".join(out)


# ---------------------------------------------------------------------------------------------
# GitHub calls and the cache (the only impure part)
# ---------------------------------------------------------------------------------------------

_HTTP = re.compile(r"HTTP (\d{3})")


def gh_api(path: str, *, tries: int = 6, runner: Callable[..., Any] = subprocess.run) -> Any:
    """`gh api PATH` as JSON. Backs off on 403/429 (rate limits) and 5xx; other errors raise."""
    delay = 20.0
    for attempt in range(1, tries + 1):
        proc = runner(["gh", "api", path], capture_output=True, text=True)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        m = _HTTP.search(proc.stderr or "")
        code = int(m.group(1)) if m else 0
        rate = code in (403, 429) and re.search(r"rate limit|abuse|too many", (proc.stderr or "") + (proc.stdout or ""), re.IGNORECASE)
        if (rate or code in (429, 500, 502, 503, 504)) and attempt < tries:
            print(f"gh api {path}: HTTP {code}, waiting {delay:.0f}s (attempt {attempt}/{tries})", file=sys.stderr)
            time.sleep(delay)
            delay = min(delay * 2, 600)
            continue
        raise RuntimeError(f"gh api {path} failed (HTTP {code or '?'}): {(proc.stderr or '').strip()[:300]}")
    raise RuntimeError(f"gh api {path}: no answer after {tries} tries")


RUN_KEEP = ("id", "run_number", "run_attempt", "event", "status", "conclusion", "head_branch", "head_sha",
            "created_at", "run_started_at", "updated_at", "html_url", "display_title", "path")


def slim_run(run: dict[str, Any]) -> dict[str, Any]:
    out = {k: run.get(k) for k in RUN_KEEP}
    out["pull_requests"] = [p.get("number") for p in run.get("pull_requests") or []]
    return out


def list_runs(repo: str, workflow: str, since: datetime, until: datetime, api: Callable[[str], Any] = gh_api) -> list[dict[str, Any]]:
    """Runs created in [since, until], one UTC day per query (a search returns at most 1,000 runs), paged explicitly."""
    runs: dict[int, dict[str, Any]] = {}
    cur = since
    while cur <= until:
        day_end = min(datetime(cur.year, cur.month, cur.day, 23, 59, 59, tzinfo=UTC), until)
        page = 1
        while True:
            data = api(f"repos/{repo}/actions/workflows/{workflow}/runs?created={iso(cur)}..{iso(day_end)}&per_page=100&page={page}")
            batch = data.get("workflow_runs") or []
            for run in batch:
                runs[run["id"]] = slim_run(run)
            if len(batch) < 100 or page >= 10:
                if page >= 10 and len(batch) == 100:
                    print(f"warning: {workflow} has over 1,000 runs on {cur:%Y-%m-%d}; the list is cut short", file=sys.stderr)
                break
            page += 1
        cur = datetime(cur.year, cur.month, cur.day, tzinfo=UTC) + timedelta(days=1)
    return sorted(runs.values(), key=lambda r: (r["created_at"], r["id"]))


def fetch_jobs(repo: str, run_id: int, api: Callable[[str], Any] = gh_api) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    page = 1
    while True:
        data = api(f"repos/{repo}/actions/runs/{run_id}/jobs?filter=all&per_page=100&page={page}")
        batch = data.get("jobs") or []
        jobs += batch
        if len(batch) < 100 or len(jobs) >= (data.get("total_count") or 0):
            return jobs
        page += 1


def run_key(run: dict[str, Any]) -> list[Any]:
    return [run.get("status"), run.get("conclusion"), run.get("run_attempt"), run.get("updated_at")]


def load_run(repo: str, run: dict[str, Any], cache: Path, refresh_incomplete: bool, offline: bool,
             api: Callable[[str], Any] = gh_api) -> dict[str, Any]:
    """The run's jobs (raw) and earlier attempts, from the cache when it is still valid: a completed
    run is refetched only when its status, attempt or updated_at changed; an unfinished one also
    with --refresh-incomplete."""
    path = cache / "jobs" / f"{run['id']}.json"
    if path.exists():
        cached = json.loads(path.read_text())
        same = cached.get("run_key") == run_key(run)
        if offline or (same and (run.get("status") == "completed" or not refresh_incomplete)):
            cached["from_cache"] = True
            return cached
    elif offline:
        return {"jobs": [], "attempts": {}, "from_cache": True}
    entry = {"run_key": run_key(run), "fetched_at": iso(datetime.now(UTC)),
             "jobs": fetch_jobs(repo, run["id"], api), "attempts": {}}
    for n in range(1, (run.get("run_attempt") or 1)):
        try:
            entry["attempts"][str(n)] = slim_run(api(f"repos/{repo}/actions/runs/{run['id']}/attempts/{n}"))
        except RuntimeError as exc:  # an old attempt can be gone; its result is then derived from its jobs
            print(f"attempt {n} of run {run['id']}: {exc}", file=sys.stderr)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(entry))
    tmp.replace(path)
    entry["from_cache"] = False
    return entry


def collect(repo: str, workflow: str, since: datetime, until: datetime, cache_dir: Path, *, refresh_incomplete: bool,
            offline: bool, workers: int) -> tuple[list[dict[str, Any]], dict[str, list], dict[str, dict]]:
    cache = cache_dir / repo.replace("/", "__") / workflow
    cache.mkdir(parents=True, exist_ok=True)
    listing = cache / f"runs_{iso(since)}_{iso(until)}.json".replace(":", "")
    if offline:
        files = sorted(cache.glob("runs_*.json"))
        if not files:
            raise SystemExit(f"--offline: no cached run list in {cache}")
        runs = json.loads((listing if listing.exists() else files[-1]).read_text())
        runs = [r for r in runs if iso(since) <= r["created_at"] <= iso(until)]
    else:
        runs = list_runs(repo, workflow, since, until)
        listing.write_text(json.dumps(runs))
    jobs_by_run: dict[str, list] = {}
    attempts: dict[str, dict] = {}
    fetched = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for run, entry in zip(runs, pool.map(lambda r: load_run(repo, r, cache, refresh_incomplete, offline), runs)):
            jobs_by_run[str(run["id"])] = entry["jobs"]
            attempts[str(run["id"])] = entry.get("attempts") or {}
            fetched += 0 if entry.get("from_cache") else 1
    print(f"{workflow}: {len(runs)} runs, {fetched} fetched, {len(runs) - fetched} from the cache", file=sys.stderr)
    return runs, jobs_by_run, attempts


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--workflow", default="ci.yml")
    ap.add_argument("--since", help="ISO UTC, e.g. 2026-12-04T00:00:00Z")
    ap.add_argument("--until", help="ISO UTC; default now")
    ap.add_argument("--cache-dir", default=".cache/ci-timings")
    ap.add_argument("--json-out")
    ap.add_argument("--md-out")
    ap.add_argument("--refresh-incomplete", action="store_true", help="refetch runs that are still queued or in progress")
    ap.add_argument("--offline", action="store_true", help="no GitHub calls: analyse what the cache holds")
    ap.add_argument("--gate-timeout-min", type=float, default=150.0)
    ap.add_argument("--job-timeout", action="append", default=[], metavar="NAME=MIN", help="another job's limit; repeatable")
    ap.add_argument("--timeout-fraction", type=float, default=0.95)
    ap.add_argument("--steps-for", default="gate", help="job whose step durations are reported ('' for none)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--compare", metavar="BEFORE_JSON",
                    help="an earlier --json-out or --baseline-out file: adds a before/after section")
    ap.add_argument("--baseline-out", help="write only what --compare reads (a small file that can be committed)")
    args = ap.parse_args(argv)
    if not args.since:
        ap.error("--since is required")
    since = parse_ts(args.since)
    until = parse_ts(args.until) if args.until else datetime.now(UTC).replace(microsecond=0)
    limits: dict[str, float] = dict(CI_JOB_TIMEOUTS_MIN) if args.workflow.endswith("ci.yml") else {}
    limits["gate"] = args.gate_timeout_min
    for item in args.job_timeout:
        name, _, value = item.partition("=")
        limits[name.strip()] = float(value)
    runs, jobs_by_run, attempts = collect(args.repo, args.workflow, since, until, Path(args.cache_dir),
                                          refresh_incomplete=args.refresh_incomplete, offline=args.offline, workers=args.workers)
    result = analyse(runs, jobs_by_run, attempts, since=since, until=until, job_limits=limits,
                     timeout_fraction=args.timeout_fraction, steps_for=args.steps_for, workflow=args.workflow, repo=args.repo)
    markdown = render_markdown(result)
    if args.compare:
        result["compare"] = compare(json.loads(Path(args.compare).read_text()), result)
        markdown += render_compare(result["compare"])
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(result, indent=1))
    if args.baseline_out:
        Path(args.baseline_out).write_text(json.dumps(baseline(result), separators=(",", ":")) + "\n")
    if args.md_out:
        Path(args.md_out).write_text(markdown)
    if not (args.md_out or args.json_out or args.baseline_out):
        print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
