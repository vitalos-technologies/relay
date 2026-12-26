#!/usr/bin/env python3
"""The weekly care report: what a script can find without a model (.github/workflows/weekly-care.yml, docs/runbooks/weekly-care.md).

One command per topic, each writing OUT/<topic>.json, then `report`, which puts them on one GitHub issue (label
`weekly-care`) beside last week's figures. Owner, 25 Dec 2026: "fix the root causes for all our flakies. use the data from
ci to find flakes. be exhaustive. do it weekly" and "keep tuning" the test times and page loads.

    python3 scripts/weekly_care.py tests|security|dead-code|speed [--days 7]
    python3 scripts/weekly_care.py report BEFORE.md > issue.md

scripts/weekly_care.json holds all that belongs to this repository: its test workflow, folders and pages, and the findings
already looked at, each with its reason and date (`tool:rule:path` and how many), so the report counts what is new and a
quiet week reads as one. The rest is the standard library, git, `gh api`, scripts/ci_timings.py and the pinned tools below:
another repository takes the same files with settings of its own (scripts/care_kit.py)."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = Path("care")
SETTINGS = ROOT / "scripts" / "weekly_care.json"
sys.path.insert(0, str(ROOT / "scripts"))
import ci_timings as ct

PROJECT = json.loads(SETTINGS.read_text())["project"]
NOT_TESTS = set(PROJECT["not_tests"])  # jobs that only report, wait or decide
# how much a run tested, by the jobs in it: the first line that fits names it
KINDS = [(name, set(jobs)) for name, jobs in PROJECT["kinds"]]
SEMGREP, ZIZMOR = "semgrep@1.140.0", "zizmor@1.16.0"
SEMGREP_RULES = ("p/security-audit", "p/python", "p/typescript", "p/react", "p/secrets", "p/owasp-top-ten")
RUFF_RULES = "S113,S202,S307,S314,S324,S501,S506,S602,S604,S605,S701,S704"


def run(*cmd: str, cwd: Path = ROOT, ok: tuple[int, ...] = (0,)) -> str:
    p = subprocess.run(cmd, cwd=cwd, check=False, capture_output=True, text=True, errors="replace")
    if p.returncode not in ok:
        raise SystemExit(f"{' '.join(cmd[:4])}… exited {p.returncode}: {(p.stderr or p.stdout)[-600:]}")
    return p.stdout


def repo() -> str:
    return os.environ.get("GITHUB_REPOSITORY") or "/".join(re.split(r"[/:]", run("git", "remote", "get-url", "origin").strip().removesuffix(".git"))[-2:])


def write(topic: str, headline: str, attention: bool, lines: list[str], data: dict) -> None:
    OUT.mkdir(exist_ok=True)
    (OUT / f"{topic}.json").write_text(json.dumps({"headline": headline, "attention": attention, "lines": lines, "data": data}, indent=1))
    print(f"{topic}: {headline}")
    print("\n".join(lines))


# --- flaky tests and CI times ---------------------------------------------------------------------------------------

FAILED = [re.compile(p) for p in (
    r"^FAILED (tests/\S+)", r"^(?:.* )?ERROR (tests/\S+)", r"^\s+\d+\) \[[^\]]+\] › (\S+:\d+):\d+ › (.*)",
    r"^\s*(?:FAIL|×)\s+((?:src|tests?)/\S+)(.*)", r"^\s*\[[^\]]+\] › (e2e/\S+:\d+):\d+ › (.*)")]


def failing_tests(log: str) -> list[str]:
    """The tests a job's log names as failed, once each (pytest, Playwright, vitest)."""
    found = []
    for line in log.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", re.sub(r"^\S+Z ", "", line))
        for rx in FAILED:
            if m := rx.match(line):
                found.append(re.sub(r"\s+", " ", " ".join(g for g in m.groups() if g)).strip(" ─")[:160])
                break
    return list(dict.fromkeys(found))


def flaky(records: list[dict], sha_of: dict[int, str]) -> list[dict]:
    """The red jobs whose commit also passed the same job: another attempt, or another run of the commit."""
    seen: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in records:
        if r["did_start"] and not r["carried_over"] and r["base"] not in NOT_TESTS and r["conclusion"] in ("success", "failure"):
            seen[sha_of[r["run_id"]], r["key"]].append(r)
    return sorted((r for rs in seen.values() if len({x["conclusion"] for x in rs}) == 2 for r in rs if r["conclusion"] == "failure"),
                  key=lambda r: r["started"])


def wall_times(records: list[dict], runs: dict[int, dict]) -> dict[str, list[float]]:
    """Minutes from a pull request's push to its last job, by how much was tested: first attempts that ran to the end."""
    by_run: dict[int, list[dict]] = defaultdict(list)
    for r in records:
        if r["attempt"] == 1:
            by_run[r["run_id"]].append(r)
    out: dict[str, list[float]] = defaultdict(list)
    for rid, rs in by_run.items():
        ran = [r for r in rs if r["did_start"] and r["completed"]]
        bases = {r["base"] for r in ran}
        kind = next((k for k, need in KINDS if need <= bases), None)
        if runs[rid]["event"] == "pull_request" and kind and not any(r["conclusion"] == "cancelled" for r in rs) and all(not r["running"] for r in rs):
            out[kind].append((max(r["completed"] for r in ran) - ct.parse_ts(runs[rid]["created_at"])).total_seconds() / 60)
    return out


def did_something(run: dict) -> bool:
    """Not a draft's run: that one ends within a minute with nothing tested, and there are four of them to every real one.
    Asking GitHub for the others' jobs alone is about 160 calls a week, not 700 (a job's token has 1,000 an hour, shared by
    every workflow of the repository)."""
    if (run.get("run_attempt") or 1) > 1 or not run.get("updated_at"):
        return True
    return (ct.parse_ts(run["updated_at"]) - ct.parse_ts(run.get("run_started_at") or run["created_at"])).total_seconds() >= 90


def job_log(job_id: int) -> tuple[str, str]:
    """A job's log, or why it could not be read. GitHub answers with an address on another host: curl leaves the key behind
    on the way there, where the runners' older `gh` takes it along and is refused."""
    path = f"repos/{repo()}/actions/jobs/{job_id}/logs"
    p = subprocess.run(["gh", "api", path], check=False, capture_output=True, text=True, errors="replace")
    if p.returncode and (key := os.environ.get("GH_TOKEN")):
        p = subprocess.run(["curl", "-fsSL", "--retry", "2", "-K", "-", f"https://api.github.com/{path}"], check=False, capture_output=True,
                           text=True, errors="replace", input=f'header = "Authorization: Bearer {key}"')
    return (p.stdout, "") if p.returncode == 0 else ("", ((p.stderr or p.stdout).strip().splitlines() or ["no answer"])[-1][:160])


def tests(days: int) -> None:
    until = datetime.now(UTC).replace(microsecond=0)
    runs = [r for r in ct.list_runs(repo(), PROJECT["workflow"], until - timedelta(days=days), until) if did_something(r)]
    cache, name = Path(".cache/weekly-care"), repo()
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = list(pool.map(lambda r: ct.load_run(name, r, cache, False, False)["jobs"], runs))
    by_id = {r["id"]: r for r in runs}
    records = [ct.job_record(j, r) for r, js in zip(runs, jobs, strict=True) for j in js]
    ct.mark_carried_over(records)
    names: Counter = Counter()
    lines, cut, unnamed, unread = [], 0, 0, 0
    for r in flaky(records, {r["id"]: r["head_sha"] for r in runs}):
        log, why_not = job_log(r["job_id"])
        found, network = failing_tests(log), "ERR_NETWORK_CHANGED" in log
        names.update(found)
        cut, unnamed, unread = cut + network, unnamed + (not found and not why_not), unread + bool(why_not)
        lines.append(f"- {r['started']:%a %d %b %H:%M} [{r['key']}]({r['url']}) on {r['runner']}{', **network change**' if network else ''}: "
                     + ("; ".join(f"`{t}`" for t in found[:6]) or (f"**its log could not be read** ({why_not})" if why_not else "no test named, read the log")))
    red = sum(r["conclusion"] == "failure" and r["did_start"] and not r["carried_over"] and r["base"] not in NOT_TESTS for r in records)
    write("tests", "; ".join([f"{len(names)} flaky tests in {len(lines)} red jobs that also passed on the same commit (of {red} red)"]
                             + [f"{n} {what}" for n, what in ((cut, "with a network change"), (unnamed, "with no test named"),
                                                              (unread, "whose log could not be read")) if n]), bool(lines),
          lines or ["No job was both red and green on the same commit."], {"flaky": sorted(names), "jobs": len(lines), "red": red, "unread": unread})
    walls = wall_times(records, by_id)
    table = ["| Pull request | runs | half finish in | nine in ten |", "|---|---|---|---|"]
    table += [f"| {k} | {len(v)} | {ct.percentile(v, 50):.0f} min | {ct.percentile(v, 90):.0f} min |" for k, _ in KINDS if (v := walls.get(k))]
    done = defaultdict(list)
    for r in records:
        if r["conclusion"] == "success" and r["did_start"] and not r["carried_over"] and r["exec_min"]:
            done[r["base"]].append((r["exec_min"], r["queue_min"] or 0))
    table += ["", "| Job | runs | works for (half / nine in ten) | waits for a machine (half / nine in ten) |", "|---|---|---|---|"]
    for base, v in sorted(done.items(), key=lambda kv: -ct.percentile([x for x, _ in kv[1]], 50)):
        work, wait = [x for x, _ in v], [x for _, x in v]
        table.append(f"| {base} | {len(v)} | {ct.percentile(work, 50):.1f} / {ct.percentile(work, 90):.1f} min | {ct.percentile(wait, 50):.1f} / {ct.percentile(wait, 90):.1f} min |")
    p90 = {k: round(ct.percentile(v, 90)) for k, v in walls.items()}
    write("ci-times", "nine in ten pull requests finish in " + (", ".join(f"{p90[k]} min ({k})" for k, _ in KINDS if k in p90) or "(none ran)"),
          p90.get(PROJECT["quick"]["kind"], 0) > PROJECT["quick"]["minutes"], table, {"p90": p90})


# --- security and dead code -----------------------------------------------------------------------------------------


def known() -> tuple[dict[str, int], dict[str, str]]:
    """What was looked at: how many of each `tool:rule:path`, and the `tool:rule`s not used here with their reasons."""
    doc = json.loads(SETTINGS.read_text())
    return {k: n for group in doc["looked_at"] for k, n in group["found"].items()}, doc["rules_not_used"]


def new_ones(found: list[tuple[str, str]], allowed: dict[str, int], not_used: dict[str, str]) -> tuple[list[str], int]:
    """The findings past what was looked at, and how many there are in all; `found` is (tool:rule:path, where). One more of
    a known kind in a file shows every one there: the script cannot tell which is new."""
    found = [(k, where) for k, where in found if k.rsplit(":", 1)[0] not in not_used]
    count = Counter(k for k, _ in found)
    return [f"- `{k}` {where}" for k, where in found if count[k] > allowed.get(k, 0)], len(found)


def zizmor() -> list[tuple[str, str]]:
    raw = run("uvx", "-q", ZIZMOR, "--offline", "--no-progress", "--format", "json", ".github/workflows", ok=(0, 10, 11, 12, 13, 14))
    out = []
    for f in json.loads(raw):
        at = next(x for x in f["locations"] if x["symbolic"].get("kind") == "Primary" or x is f["locations"][-1])
        path = Path(next(iter(at["symbolic"]["key"].values()))["given_path"]).name
        severity = f["determinations"]["severity"]
        if severity in ("High", "Medium"):
            line = at["concrete"]["location"]["start_point"]["row"] + 1
            out.append((f"zizmor:{f['ident']}:{path}", f".github/workflows/{path}:{line} {f['desc']} ({severity.lower()})"))
    return out


def semgrep() -> list[tuple[str, str]]:
    rules = [x for r in SEMGREP_RULES for x in ("--config", r)]
    raw = run("uvx", "-q", "--with", "pydantic<2.12", SEMGREP, "scan", "--metrics=off", "--quiet", "--json", "--timeout", "20", *rules, *PROJECT["code"], ok=(0, 1))
    return [(f"semgrep:{r['check_id'].split('.')[-1]}:{r['path']}", f"{r['path']}:{r['start']['line']} {r['extra']['message'].split('. ')[0][:160]}")
            for r in json.loads(raw)["results"]]


def ruff() -> list[tuple[str, str]]:
    raw = run("uvx", "-q", "ruff@0.14.0", "check", "--isolated", "--select", RUFF_RULES, "--output-format", "json", *PROJECT["python"], "--exclude", "tests", ok=(0, 1))
    return [(f"ruff:{r['code']}:{(p := str(Path(r['filename']).relative_to(ROOT)))}", f"{p}:{r['location']['row']} {r['message'][:120]}") for r in json.loads(raw)]


def commands(topic: str) -> tuple[list[str], list[str]]:
    """The project's own commands for a topic: what each said, and the names of those that failed."""
    lines, failed = [], []
    for name, command in PROJECT["commands"].get(topic, []):
        p = subprocess.run(["bash", "-c", command], cwd=ROOT, check=False, capture_output=True, text=True, errors="replace")
        failed += [name] if p.returncode else []
        said = [x for x in (p.stdout + p.stderr).splitlines() if x.strip()]
        said = [x for x in said if re.search(r"^== |GHSA|CVE|PYSEC|FAIL|vulnerab|Severity", x)] or said[-15:]
        lines += [f"**{name}:** {'it found something' if p.returncode else 'fine'}", *(f"> {x[:200]}" for x in said[:20]), ""]
    return lines, failed


def security(_days: int) -> None:
    lines, data = [], {}
    for name, tool, on in (("the workflows (zizmor)", zizmor, True), ("the code (Semgrep)", semgrep, PROJECT["code"]),
                           ("the Python (ruff's security rules)", ruff, PROJECT["python"])):
        if not on:
            continue
        fresh, total = new_ones(tool(), *known())
        data[tool.__name__] = {"new": len(fresh), "known": total - len(fresh)}
        lines += [f"**{name[0].upper()}{name[1:]}:** {len(fresh)} new, {total - len(fresh)} already looked at", *fresh[:40], ""]
    said, failed = commands("security")
    new = sum(v["new"] for v in data.values())
    write("security", f"{new or 'no'} new findings; " + (f"needs a look: {', '.join(failed)}" if failed else "packages fine"), bool(new or failed), lines + said,
          data | {"failed": failed})


def dead_code(_days: int) -> None:
    """Python nothing calls, in the folders named in `unused`, and what the project's own commands say."""
    look, callers = PROJECT["unused"]["look_in"], PROJECT["unused"]["callers"]
    raw = run("uvx", "-q", "vulture@2.14", "--min-confidence", "60", "--ignore-decorators", "@app.*,@*.command*,@*_app.*,@pytest.*", *look, *callers,
              ok=(0, 1, 3)) if look else ""
    found = []
    for line in raw.splitlines():
        if (m := re.match(r"(\S+?):(\d+): (unused (?:function|method|class|import|property) '(\w+)')", line)) and m[1].startswith(tuple(f"{x}/" for x in look)) \
                and "/tests/" not in m[1]:
            found.append((f"vulture:{m[4]}:{m[1]}", f"{m[1]}:{m[2]} {m[3]}"))
    fresh, total = new_ones(found, *known())
    said, failed = commands("dead-code")
    write("dead-code", f"{len(fresh)} unused functions or classes not looked at yet" + (f"; needs a look: {', '.join(failed)}" if failed else ""),
          bool(fresh or failed), (fresh[:80] or ["Nothing new."]) + ["", *said], {"new": len(fresh), "known": total - len(fresh)})


# --- page speed -----------------------------------------------------------------------------------------------------


def speed(_days: int) -> None:
    """The live site as a slow phone sees it, nothing cached: the middle of three loads (scripts/page_speed.cjs)."""
    if not PROJECT["pages"]:
        return write("speed", "no live pages named", False, ["Name them in the settings once the site is live."], {})
    signed_in, limit = bool(os.environ.get("TEST_MEMBER_EMAIL")), PROJECT["main_content_seconds"]
    pages = [p for p in PROJECT["pages"] if signed_in or not p[2]]
    out = OUT.resolve() / "speed-raw.json"
    OUT.mkdir(exist_ok=True)
    subprocess.run(["node", "scripts/page_speed.cjs", json.dumps(pages), "3"], cwd=ROOT, check=True, 
                   env={"BASE": PROJECT["site"], "COOKIES": json.dumps(PROJECT["cookies"]), **os.environ, "OUT": str(out)})
    rows = [r if r.get("lcp") else r | {"err": True} for r in json.loads(out.read_text())]  # no main content seen: not measured
    slow = [r["name"] for r in rows if r.get("err") or r["lcp"] > limit * 1000]
    lines = ["| Page | main content | fully loaded | server answers | size | JavaScript |", "|---|---|---|---|---|---|"]
    lines += [f"| {r['name']} | not measured | | | | |" if r.get("err") else
              f"| {r['name']} | {'**' if r['name'] in slow else ''}{r['lcp'] / 1000:.1f} s{'**' if r['name'] in slow else ''} | {r['load'] / 1000:.1f} s | {r['ttfb']:.0f} ms | "
              f"{r['kb']:.0f} KB | {r['js']:.0f} KB |" for r in rows]
    if len(pages) < len(PROJECT["pages"]):
        lines += ["", "Signed-in pages are not here: the key that signs a test member in never goes to a machine that runs pull requests' tests."]
    write("speed", f"{len(rows) - len(slow)} of {len(rows)} pages show their main content within {limit:.0f} s" + (f"; slower: {', '.join(slow)}" if slow else ""),
          bool(slow), lines, {r["name"]: None if r.get("err") else round(r["lcp"]) for r in rows})


# --- the issue ------------------------------------------------------------------------------------------------------

TOPICS = [("tests", "Flaky tests"), ("ci-times", "Test times"), ("security", "Security"), ("speed", "Page speed"), ("dead-code", "Dead code")]
DATA = "weekly-care-data:"


def report(before: str, now: datetime, url: str) -> str:
    """The issue's text: this week beside last week, then each topic folded; the figures kept in a marker for next week."""
    m = re.search(rf"<!-- {DATA} (.*?) -->", before)
    last = json.loads(m.group(1)) if m else {}
    got = {t: json.loads(f.read_text()) if (f := OUT / f"{t}.json").is_file() else None for t, _ in TOPICS}
    out = ["<!-- weekly-care-report -->", f"**{now:%a} {now.day} {now:%b %Y}**, by a script ([run]({url})). What each topic's owner does with it: {PROJECT['runbook']}.", "",
           "| | This week | Last week |", "|---|---|---|"]
    for t, title in TOPICS:
        g = got[t]
        out.append(f"| {'🔴' if g is None else '🟠' if g['attention'] else '🟢'} **{title}** | {g['headline'] if g else 'the check itself failed: read the run'} | {last.get(t, '')} |")
    for t, title in TOPICS:
        if got[t]:
            out += ["", f"<details><summary>{title}</summary>", "", *got[t]["lines"], "", "</details>"]
    text = "\n".join(out)[:60_000]
    return text + f"\n\n<!-- {DATA} {json.dumps({t: g['headline'] for t, g in got.items() if g})} -->\n"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("topic", choices=["tests", "security", "dead-code", "speed", "report"])
    ap.add_argument("before", nargs="?", help="report: the issue's text so far")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--url", default="")
    a = ap.parse_args(argv)
    if a.topic == "report":
        before = Path(a.before).read_text() if a.before and Path(a.before).is_file() else ""
        print(report(before, datetime.now(UTC), a.url))
    else:
        {"tests": tests, "security": security, "dead-code": dead_code, "speed": speed}[a.topic](a.days)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
