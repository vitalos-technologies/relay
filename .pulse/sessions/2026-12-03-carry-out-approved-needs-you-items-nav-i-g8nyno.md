---
pulse: session/1
session: session_014Kmrfi2S6sV4Y8VpG8nYNo
url: https://claude.ai/code/session_014Kmrfi2S6sV4Y8VpG8nYNo
account: research
surface: cloud
agent: claude-code
branch: claude/needs-you-approved-g8nyno
title: Carry out approved Needs-you items: nav/inbox decisions, Admin G-A1/G-A5, ARM deploy files, tag commands, network app setup steps
status: done
started: 2026-12-03T15:51Z
updated: 2026-12-03T16:04Z
prs:
---

## Goal
Carry out approved Needs-you items: nav/inbox decisions, Admin G-A1/G-A5, ARM deploy files, tag commands, network app setup steps

## Next

## Needs Temitope
- Say open the PR to merge claude/needs-you-approved-g8nyno into main
- Push tags v2.0.0 v3.0.0 v3.1.0 (commands in docs/activation/OWNER_STEPS_2026-12-03.md)
- Publish privacy notice and terms before network app reviews

## Blockers

## Log
- 2026-12-03 15:51Z: Started: Carry out approved Needs-you items: nav/inbox decisions, Admin G-A1/G-A5, ARM deploy files, tag commands, network app setup steps
- 2026-12-03 16:02Z: Based work on claude/dazzling-pasteur-8yny50 (latest build; main is behind) merged with main
- 2026-12-03 16:02Z: G-A1 done: Instance setup is platform-operator-only once an operator exists (D35); tests pass
- 2026-12-03 16:02Z: G-A5 done: web role reads pgboss.job only (D36); grant verified
- 2026-12-03 16:02Z: Nav grouping (D28) and phone-bar inbox (D29) were already done on the build branch
- 2026-12-03 16:02Z: Threads uninstall and delete callbacks added (needed for Threads app review); tests pass
- 2026-12-03 16:02Z: Owner steps written: docs/activation/OWNER_STEPS_2026-12-03.md (tags, hosting, email, network apps, integrations, AI)
- 2026-12-03 16:04Z: Small-disk hosting: runbook section 0, update.sh --release-job; build.sh --with-keycloak verified on amd64 here (gzip tar 554 MB, loads cleanly); not yet run on ARM
- 2026-12-03 16:04Z: Status done: Approved items carried out on claude/needs-you-approved-g8nyno: D35 G-A1, D36 G-A5, D37 small-disk ARM kit, Threads callbacks, owner steps doc. Waiting on owner: PR to main, tags, legal pages, DNS, SMTP, app sign-ups
