#!/usr/bin/env python3
"""What the Claude review reads, in parts small enough to be read, and whether it read them.

Used by .github/workflows/claude-review.yml; REVIEW.md says what counts as a finding and which paths are left out. Only
the standard library and git, so another repository can take the workflow, this file and a REVIEW.md of its own.

Why (Owner, 25 Dec 2026: "Is claude code review still working well?"): of the 198 reviews of 13–25 Dec, 18 were green
without having written a word, and releases of up to 87,000 changed lines were "read" in under two minutes, while the
small PRs inside them, drafts until the release merged them, were never reviewed at all. So:

- only what no earlier review has read is read again (`unread`): a new push to a PR, or a release, means its new commits,
  the conflicts it resolved, and the component PRs whose merged head nobody reviewed;
- it is cut into chunk files a single Read shows in full, at most PART_LINES lines to a reader (`split`);
- afterwards the reader's own record says which lines it was shown (`shown`); an unread line, or no summary, fails the
  review. Nothing is left out silently: the comment lists what was, and why.

The commands, in the workflow's order: `heads`, `plan`, `part K`, `check K FILE`, `comment`. None of them holds a token:
the workflow's own `gh` steps fetch and post."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

CHUNK_LINES, CHUNK_BYTES = 600, 45_000  # one Read shows 2,000 lines or about 25,000 tokens
PART_LINES = 3_000  # to one reader: past this the 13–25 Dec reviews spent seconds on thousands of lines
MAX_PARTS = 10
LONG_LINE = 1_000  # Read cuts a line at 2,000 characters, so a longer one is wrapped here instead
OUT = Path("claude-review")
MARK, READ = "<!-- claude-review-summary -->", "claude-review-read:"
KEEP_READS = 60  # commits remembered as read in the PR's comment


def git(*args: str) -> str:
    return subprocess.run(["git", "-c", "core.quotePath=false", *args], check=True, capture_output=True,
                          text=True, errors="replace").stdout


@lru_cache(None)
def parents_of(commit: str) -> tuple[str, ...]:
    return tuple(git("rev-list", "--parents", "-n", "1", commit).split()[1:])


@lru_cache(None)
def is_ancestor(a: str, b: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b], check=False, capture_output=True).returncode == 0


# --- what is unread -------------------------------------------------------------------------------------------------


def chain(head: str, base: str, read: set[str]) -> tuple[list[tuple[str, list[str]]], bool]:
    """`head`'s own commits, newest first, each with its other parents, back to `base` or to a commit already read;
    and whether it was a read one that ended it."""
    out: list[tuple[str, list[str]]] = []
    at = head
    while at not in read and not is_ancestor(at, base):
        parents = parents_of(at)
        out.append((at, list(parents[1:])))
        if not parents:
            return out, False
        at = parents[0]
    return out, at in read


def components(head: str, base: str, read: set[str]) -> list[str]:
    """The heads of the branches merged into `head` (and into them) that are not `base`'s own commits."""
    found: list[str] = []
    for _, others in chain(head, base, read)[0]:
        for p in others:
            if p not in found and p not in read and not is_ancestor(p, base):
                found += [x for x in [p, *components(p, base, read)] if x not in found]
    return found


def unread(head: str, base: str, read: set[str], names: dict[str, str] | None = None) -> list[tuple[str, str]]:
    """(what it is, its diff) for every change in `head` that neither `base` nor an earlier review has."""
    names, read = names or {}, set(read)

    def walk(at: str, label: str) -> list[tuple[str, str]]:
        commits, from_read = chain(at, base, read)
        merged = [p for _, others in commits for p in others if not is_ancestor(p, base)]
        if not commits:
            return []
        whole = (label, git("diff", "--no-ext-diff", "-M", git("merge-base", base, at).strip(), at))
        if not merged and not from_read:
            return [whole]
        units: list[tuple[str, str]] = []
        for commit, others in reversed(commits):
            subject = git("show", "-s", "--format=%h %s", commit).strip()
            for p in others:
                if p not in read and not is_ancestor(p, base):
                    units += walk(p, names.get(p) or f"merged branch {p[:9]}")
                    read.add(p)
            how = ["--remerge-diff"] if others else ["--no-ext-diff", "-M"]
            what = "how a merge was resolved" if others else "commit"
            units.append((f"{label}: {what} {subject}", git("show", "--format=", *how, commit)))
        units = [u for u in units if u[1].strip()]
        # many small commits after the last review can add up to more than the change itself
        if not merged and sum(d.count("\n") for _, d in units) > whole[1].count("\n"):
            return [whole]
        return units

    return walk(head, names.get(head, "this change"))


# --- cutting it up --------------------------------------------------------------------------------------------------


def left_out_globs(review_md: str) -> list[str]:
    """The paths REVIEW.md leaves out: the backticked globs in the list under its "Not reviewed" heading."""
    m = re.search(r"^## Not reviewed\b.*?$(.*?)(?=^## |\Z)", review_md, re.MULTILINE | re.DOTALL)
    return re.findall(r"^\s*- `([^`]+)`", m.group(1), re.MULTILINE) if m else []


def matches(path: str, glob: str) -> bool:
    rx = "".join({"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}.get(t, re.escape(t)) for t in re.split(r"(\*\*/|\*\*|\*)", glob))
    return re.fullmatch(rx if "/" in glob else "(?:.*/)?" + rx, path) is not None


def files_of(diff: str) -> list[tuple[str, list[str]]]:
    """(path, lines) for every file of a git diff."""
    out: list[tuple[str, list[str]]] = []
    for block in re.split(r"^(?=diff --(?:git|cc) )", diff, flags=re.MULTILINE):
        if block.strip():
            lines = block.rstrip("\n").split("\n")
            m = re.match(r"diff --cc (.*)|diff --git a/.* b/(.*)", lines[0])
            out.append(((m.group(1) or m.group(2)) if m else "?", lines))
    return out


def body_of(lines: list[str]) -> list[str]:
    """A file's diff as the reader gets it: nothing for a pure rename or a binary, one line for a deleted file."""
    hunks = next((i for i, x in enumerate(lines) if x.startswith("@@")), None)
    if hunks is None:
        return []
    if any(x.startswith("deleted file mode") for x in lines[:hunks]):
        return [lines[0], f"# deleted, {sum(x.startswith('-') for x in lines[hunks:])} lines"]
    out = [x for x in lines[:hunks] if not x.startswith(("index ", "similarity index"))]
    for x in lines[hunks:]:
        out += [x[:LONG_LINE], *(f"\\ (same line) {x[i:i + LONG_LINE]}" for i in range(LONG_LINE, len(x), LONG_LINE))]
    return out


def pieces(path: str, lines: list[str]) -> list[list[str]]:
    """A file's diff in pieces of at most one chunk; a hunk that is cut goes on under a header with its line number."""
    out: list[list[str]] = [[]]
    size, new = 0, 0
    for x in lines:
        if m := re.match(r"@@+ .*?\+(\d+)", x):
            new = int(m.group(1))
        if out[-1] and (len(out[-1]) >= CHUNK_LINES or size + len(x.encode()) > CHUNK_BYTES):
            out.append([f"# {path}, continued", *([] if x.startswith("@@") else [f"@@ continued, +{new} @@"])])
            size = 0
        out[-1].append(x)
        size += len(x.encode()) + 1
        if not x.startswith(("-", "\\", "@@", "diff ", "+++ ", "--- ")):
            new += 1
    return out


def split(units: list[tuple[str, str]], globs: list[str]) -> tuple[list[list[list[str]]], list[str], list[str]]:
    """The parts, each a list of chunks, each a list of lines; the paths left out; and what is past MAX_PARTS."""
    parts: list[list[list[str]]] = [[[]]]
    left_out, too_much = [], []

    def room(part: list[list[str]]) -> int:
        return PART_LINES - sum(map(len, part))

    for label, diff in units:
        named = False
        for path, raw in files_of(diff):
            if any(matches(path, g) for g in globs):
                left_out.append(path)
                continue
            if not (body := body_of(raw)):
                continue
            if len(body) > room(parts[-1]) and room(parts[-1]) < PART_LINES / 2:
                parts.append([[]])
                named = False
            for piece in pieces(path, body):
                if room(parts[-1]) < len(piece) and parts[-1] != [[]]:
                    parts.append([[]])
                    named = False
                head = [] if named else [f"##### {label}"]
                chunk = parts[-1][-1]
                if chunk and (len(chunk) + len(piece) > CHUNK_LINES or sum(len(x.encode()) + 1 for x in chunk + piece) > CHUNK_BYTES):
                    parts[-1].append(chunk := [])
                chunk += head + piece
                named = True
            if len(parts) > MAX_PARTS:
                too_much.append(f"{path} ({label})")
    return [p for p in parts[:MAX_PARTS] if p != [[]]], sorted(set(left_out)), too_much


# --- was it read ----------------------------------------------------------------------------------------------------


def shown(messages: list[dict], name: str) -> set[int]:
    """The line numbers of the file `name` that Read showed, from the session's own record (numbered lines)."""
    asked, seen = set(), set()
    for m in messages:
        content = (m.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use" and block.get("name") == "Read":
                if str((block.get("input") or {}).get("file_path", "")).endswith(name):
                    asked.add(block.get("id"))
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in asked and not block.get("is_error"):
                text = block.get("content")
                if isinstance(text, list):
                    text = "\n".join(t.get("text", "") for t in text if isinstance(t, dict))
                seen |= {int(n) for n in re.findall(r"^\s*(\d+)(?:\t|→)", text or "", re.MULTILINE)}
    return seen


def findings(summary: str) -> dict[str, int]:
    return {p: len(re.findall(rf"^\W*{p}\b", summary, re.MULTILINE)) for p in ("P1", "P2")}


def verdict(plan: dict, results: dict[int, dict | None]) -> tuple[bool, list[str]]:
    """Whether everything was read, and what was not."""
    wrong = ["the change could not be cut into parts: see the job `plan`"] if plan.get("failed") else []
    for k in range(1, plan["parts"] + 1):
        r = results.get(k)
        where = f"part {k} of {plan['parts']}" if plan["parts"] > 1 else "the reader"
        if not r:
            wrong.append(f"{where} did not finish")
            continue
        if r["read"] < r["lines"]:
            wrong.append(f"{where} was shown {r['read']:,} of its {r['lines']:,} lines")
        if not r["summary"].strip():
            wrong.append(f"{where} wrote no summary")
    if plan["too_much"]:
        wrong.append(f"{len(plan['too_much'])} files are past what one review reads ({MAX_PARTS} parts): put the label `review` on "
                     f"the PRs they come from, then run this again. " + ", ".join(f"`{x}`" for x in plan["too_much"][:20]))
    return not wrong, wrong


def comment(plan: dict, results: dict[int, dict | None], before: str, now: str) -> tuple[bool, str]:
    """The PR's one summary comment (this read, the earlier ones folded, the commits read as a marker)."""
    ok, wrong = verdict(plan, results)
    # the reader's words are shaped by the change it read: they must not be able to write this comment's own markers
    texts = [r["summary"].strip()[: 45_000 // len(results)].replace("<!--", "&lt;!--") for _, r in sorted(results.items()) if r and r["summary"].strip()]
    n = {p: sum(findings(t)[p] for t in texts) for p in ("P1", "P2")}
    found = f"{n['P1']} P1, {n['P2']} P2" if any(n.values()) else "no findings"
    lines = sum((r or {}).get("read", 0) for r in results.values())
    what = f"{lines:,} changed lines read" if plan["parts"] else "nothing read" if wrong else "nothing new to read"
    title = f"Claude review: {found}" if ok else "Claude review: NOT COMPLETE"
    out = [MARK, f"**{title}** · {what} · {plan['head'][:9]}", ""]
    out += [f"- **Not read:** {w}" for w in wrong]
    out += [t for t in texts if any(findings(t).values())]
    if plan["units"]:
        out += ["", f"<details><summary>What was read ({len(plan['units'])})</summary>", "", *(f"- {u}" for u in plan["units"][:80]), "", "</details>"]
    if plan["left_out"]:
        out += ["", f"<details><summary>Left out by REVIEW.md ({len(plan['left_out'])})</summary>", "",
                *(f"- `{p}`" for p in plan["left_out"][:80]), "", "</details>"]
    history = re.findall(r"^- \d{1,2} \w{3} \d{4} .*$", before, re.MULTILINE)
    if m := re.search(r"^\*\*(Claude review: .*)$", before, re.MULTILINE):
        when = re.search(r"<!-- at (.*?) -->", before)
        history.insert(0, f"- {when.group(1) if when else '?'} {m.group(1).replace('**', '')}")
    if history:
        out += ["", "<details><summary>Earlier reads</summary>", "", *history[:15], "", "</details>"]
    read = read_commits(before)
    if ok:
        read = [plan["head"], *(x for x in plan["heads"] if x not in read), *(x for x in read if x != plan["head"])]
    out += ["", f"<!-- at {now} -->", f"<!-- {READ} {' '.join(read[:KEEP_READS])} -->"]
    return ok, "\n".join(out) + "\n"


def read_commits(text: str) -> list[str]:
    """Only from a marker that has a line to itself, as `comment` writes it: not from a summary, a title or a file name."""
    return [sha for m in re.findall(rf"^<!-- {READ} ([0-9a-f ]*) -->\r?$", text, re.MULTILINE) for sha in m.split()]


# --- the commands ---------------------------------------------------------------------------------------------------


def output(**values: object) -> None:
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.writelines(f"{k}={v if isinstance(v, str) else json.dumps(v)}\n" for k, v in values.items())


def cut(plan: dict) -> tuple[list[tuple[str, str]], list[list[list[str]]], list[str], list[str]]:
    globs = left_out_globs(Path("REVIEW.md").read_text())
    units = unread(plan["head"], plan["base"], set(plan["read"]), plan["names"])
    return (units, *split(units, globs))


def main(argv: list[str], env: dict[str, str]) -> int:
    cmd = argv[0]
    if cmd == "heads":  # the commits whose reviews the next step looks up, one per line
        for sha in components(env["HEAD_SHA"], git("rev-parse", env["BASE"]).strip(), set()):
            print(sha)
        return 0
    if cmd == "plan":  # heads.tsv: commit, PR number, title; reviews.txt: the review comments of this PR and of those
        named = [x.split("\t") for x in Path(env["HEADS"]).read_text().splitlines() if x.count("\t") >= 2]
        plan = {"head": env["HEAD_SHA"], "base": git("rev-parse", env["BASE"]).strip(),
                "names": {sha: f"PR #{n} ({title})"[:160] for sha, n, title, *_ in named}}
        mine = components(plan["head"], plan["base"], set())
        ours = set(mine) | {sha for sha, _ in chain(plan["head"], plan["base"], set())[0]}
        plan["read"] = sorted(set(read_commits(Path(env["REVIEWS"]).read_text())) & ours)
        units, parts, left_out, too_much = cut(plan)
        plan |= {"parts": len(parts), "units": [u for u, _ in units][:200], "left_out": left_out[:200], "too_much": too_much[:200], "heads": mine[:KEEP_READS]}
        for u, d in units:
            print(f"{d.count(chr(10)):>7,} lines  {u}")
        print(f"{sum(len(c) for p in parts for c in p):,} lines to read in {len(parts)} part(s); left out: {len(left_out)} files; too much: {len(too_much)} files")
        output(plan=plan, parts=list(range(1, len(parts) + 1)))
        return 0
    # no plan: the job before this one failed, and the comment says so
    plan = json.loads(env.get("PLAN") or "null") or {"head": env["HEAD_SHA"], "parts": 0, "units": [], "left_out": [], "too_much": [], "heads": [], "failed": True}
    if cmd == "part":
        k = int(argv[1])
        OUT.mkdir(exist_ok=True)
        units, parts, _, _ = cut(plan)
        index = [f"Part {k} of {len(parts)}. Read every file below from its first line to its last:", ""]
        for i, chunk in enumerate(parts[k - 1], 1):
            (OUT / f"{i:02}.diff").write_text("\n".join(chunk) + "\n")
            index.append(f"- claude-review/{i:02}.diff ({len(chunk)} lines)")
        (OUT / "index.md").write_text("\n".join(index) + "\n")
        print("\n".join(index))
        return 0
    if cmd == "check":
        k, log = int(argv[1]), Path(argv[2] or "missing")
        messages = json.loads(log.read_text()) if log.is_file() else []
        chunks = {p.name: p.read_text().count("\n") for p in sorted(OUT.glob("*.diff"))}
        seen = {name: len(shown(messages, f"claude-review/{name}") & set(range(1, n + 1))) for name, n in chunks.items()}
        text = (OUT / "summary.md").read_text() if (OUT / "summary.md").is_file() else ""
        result = {"lines": sum(chunks.values()), "read": sum(seen.values()), "summary": text[:12_000]}
        for name, n in chunks.items():
            print(f"{name}: {seen[name]} of {n} lines shown")
        output(**{f"p{k}": result})
        ok, wrong = verdict({"parts": 1, "too_much": []}, {1: result})
        print("\n".join(f"::error::{w}" for w in wrong))
        return 0 if ok else 1
    if cmd == "comment":
        given = json.loads(env.get("RESULTS") or "{}") or {}
        results = {k: json.loads(given[f"p{k}"]) if given.get(f"p{k}") else None for k in range(1, plan["parts"] + 1)}
        ok, text = comment(plan, results, Path(env["BEFORE"]).read_text(), datetime.now(UTC).strftime("%-d %b %Y %H:%M UTC"))
        Path(env["COMMENT"]).write_text(text)
        print(text)
        output(complete="true" if ok else "false")
        return 0
    raise SystemExit(f"unknown command {cmd}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:], dict(os.environ)))
