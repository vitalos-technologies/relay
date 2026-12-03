---
pulse: status/1
project: relay
name: Relay (social publishing)
repo: vitalos-technologies/relay
visibility: public
stage: Built – activation pending
health: amber
progress: 85
updated: 2026-12-03
updated_by: session_014Kmrfi2S6sV4Y8VpG8nYNo (research)
---

# Relay (social publishing): status

## Summary
Relay (formerly Social Lite) is a lightweight social publishing app for teams with scheduling, approvals, analytics, a unified inbox and integrations across ten networks. It is not the assistant on vitalos.co.uk (that lives in vitalos-platform; Askbridge is its product version). The build queue is complete through V5, documentation and the Help Centre, and is tested locally on simulated transports. Stage moved to "Built – activation pending" on 3 Dec 2026: the owner approved all open items, the product decisions and the small-disk ARM deployment kit are done, and what remains is activation (hosting install, email, network app reviews, integration accounts). The latest code is on a branch waiting to merge into main.

## Now
- Owner approvals of 3 Dec carried out on branch claude/needs-you-approved-g8nyno

## Next
- Merge the release branch into main (merge commit), then run the arm64 image workflow
- Install on the shared VM in small-disk mode (runbook section 0)
- Network app reviews and integration accounts (owner steps doc)
- Other follow-ups: tracked privately on Pulse.

## Needs Temitope
- Say "open the PR" to merge the release branch into main
- Push version tags v2.0.0, v3.0.0, v3.1.0 (exact commands in docs/activation/OWNER_STEPS_2026-12-03.md)
- Publish a privacy notice and terms (required by every network app review)
- Other items: docs/activation/OWNER_STEPS_2026-12-03.md; details tracked privately on Pulse.

## Blockers
- Tracked privately on Pulse (this repository is public).

## Links
- Owner steps: docs/activation/OWNER_STEPS_2026-12-03.md
- Deployment runbook: docs/runbooks/oracle-vm-deployment.md
