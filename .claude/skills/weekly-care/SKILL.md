---
name: weekly-care
description: One part of this project's weekly upkeep, done alone and kept small - flaky-tests, security, speed, unused-code, documents or odd-inputs. The scheduled tasks use it; use it too when asked to do one of these by hand.
---

# Weekly care

You do one topic, the one named in the request. Start from the Monday report: the open issue labelled `weekly-care`
(`gh api "repos/{owner}/{repo}/issues?labels=weekly-care&state=open"`). If there is none, or it is more than eight days old, make your own part: `python3 scripts/weekly_care.py tests` (or `security`, `dead-code`, `speed`).

## For every topic

1. **Nothing to do is a good result.** Say so in one line on that issue and stop. Don't go looking for other work.
2. **Check nobody is on it:** the open pull requests that touch the same files, and the streams `HANDOFF.md` says are running.
3. **One small draft pull request,** from a branch `claude/weekly-<topic>-<date>`, under about 300 changed lines. Take the
   worst one or two things, finish them, and list the rest.
4. **Fix the cause.** Never skip, repeat, loosen or delete a test to get green, never lower a limit, never
   silence a finding in the code.
5. **Prove it** with the `verify` skill, and say what you ran and saw in the pull request.
6. **Ask for a review once,** with the label `review` on the draft. Fix what it gets right.
7. **Stay out of production:** don't merge, mark ready, or connect a real account, network or paid service. Simulated
   destinations only. No helper agents.
8. **Leave one comment** on the report's issue, under 100 words: what you looked at, the pull request, what you left and
   why. Someone else checks it before it is merged.

This repository is public: everything you write in it can be read by anyone. Keep a Pulse session file (`.pulse/README.md`).

## flaky-tests (Monday)

Take a test from the report that has no cause yet. Read both logs of the commit, the red one and the green one
(`gh api repos/{owner}/{repo}/actions/jobs/<id>/logs`), and ask what differed: the hour or the date, a delivery that another
test claimed first, a one-time code used twice in the same 30 seconds, a simulated account left set to fail, Keycloak or
storage not ready yet, a tool missing on the machine. Make it fail here first: many repeats, that order, or that clock
(`faketime`). If a customer could meet the same fault, fix the product; otherwise the test. A longer limit is a fix only when
the log shows the work simply took that long.

## security (Tuesday)

The issue has counts only. For the list, run `UV_PYTHON=3.13 python3 scripts/weekly_care.py security` on your own machine
(the scanners do not install on a newer Python). For each new finding: who can reach it, and with what?

- **Not a fault here:** it goes into `scripts/weekly_care.json` with its reason, in words that teach nobody anything.
- **A real hole:** never describe it in an issue, a commit, a pull request, a Pulse file or `weekly_care.json`; they are all
  public. Tell the owner in the session what is at risk and what you suggest, and wait before you push a fix that shows it.
  The fix comes with a test in which the attack is refused.
- **Packages:** any advisory whose fix is in the same major version, with the suites of what you updated. What the product
  ships goes first: CI's own audit step stops every pull request while one of those is open.

## speed (Wednesday)

Nothing is live yet, so there are no pages to measure: take the job that keeps pull requests waiting longest. One change,
measured with the same tool before and after, three runs each. If the difference is within the noise, throw it away and say
so. `docs/PERFORMANCE_BUDGETS.md` has the product's own limits. Once a site is live, put its public pages in
`scripts/weekly_care.json` (`site`, `pages`) and take turns.

## unused-code (Thursday)

`npx --yes knip@5 --include files,dependencies` gives the whole list (`knip.json`; the worker's packages are left out because
its bundle loads them when it runs). For each name, look for it as text too (`git grep`): routes, job names, permissions and
flags are used by name. Remove the code with its tests and its lines in the documents. Then one finished switch: a flag that
has been on for everyone for a month and is neither a kill switch nor a plan's limit. Name it for the owner to confirm.

## documents (Friday)

Take the three pages whose code changed most since they were last edited (`git log`): `README.md`, `HANDOFF.md`,
`docs/ARCHITECTURE.md`, `docs/API.md`, `docs/OPERATIONS.md`, `docs/PROVIDER_CAPABILITIES.md`. Read the code they describe and
follow their steps. Correct what is wrong. Leave `docs/specs`, `docs/queue` and `evidence` alone: they are records.

## odd-inputs (Saturday)

One area a week, in turn: the JSON API and its query strings, the composer, CSV imports and exports, uploads, webhooks from
the networks, the MCP tools, times and time zones. Send it what nobody planned for: empty, very long, the wrong type, missing
and repeated fields, other alphabets, other time zones, midnight and the clock change, huge and negative numbers, thousands
of variations from a fixed seed, for a few minutes at most and only on your own machine. For each crash or wrong answer: the
smallest input that causes it, the fix, and an ordinary test with it. If it is a security hole, follow Tuesday's rule.
