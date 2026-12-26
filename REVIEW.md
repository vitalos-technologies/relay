# What a review looks for

The standard for every code review here: the automatic one on each pull request (`.github/workflows/claude-review.yml`), one
session checking another's, and `/code-review`. The rules come from `HANDOFF.md`, `docs/ARCHITECTURE.md`,
`docs/DECISIONS.md` and `docs/V2_THREAT_MODEL.md`; this page says which breaches count.

## Report

Real defects only, each with the input or state that breaks it:

- **Publishing twice, or not at all:** a send without the current fencing token; an **Unknown** result sent again without a
  person accepting the risk; a published destination sent again by a retry; a wake-up whose loss loses the post, not only
  delays it; anything sent after a pause, a cancellation or past its deadline.
- **Publishing what was not approved:** an edit after approval that still goes out; an approval counted for another revision,
  destination or time; somebody approving their own work where the workspace forbids it; the check at dispatch left out.
- **Simulated taken for real:** a mock transport for anything but an `is_mock` connection with a `mock_` ID, or in production;
  a real connection that falls back to it; a simulated or missing result shown as published; a missing credential that
  reads as success.
- **One customer seeing another's data:** a query without `workspace_id`, a service path without `authorize()` or its brand
  check, a cross-tenant ID that answers anything but 404, a tenant taken from a webhook's body. Always P1.
- **Roles:** a grant above the giver's own ceiling or to oneself; a guest who reads internal notes, the library or another
  post; a sensitive action without a fresh second step; a removed person whose session or queued work goes on.
- **Security:** a secret or a token (Telegram's `/bot<token>/` addresses too) in code, a log, an error or an export; a change
  without the CSRF token or the origin check; a request to an address that is not on the allowed list, or a redirect
  followed; an upload used before it is decoded, limited and stripped; a CSV cell that starts a formula.
- **Outside services:** a webhook believed before its signature, time window and repeat check; an existing Telegram webhook
  overwritten; a paid read or write (X) past the workspace's budget.
- **Time:** the browser's zone used to read what somebody typed; a schedule without its zone and wall time; the hour that
  comes twice or never when the clocks change.
- **Live database changes:** an edited migration (they are checksummed and frozen once applied), one that is not safe on a
  table with rows, that gives the app or worker role more than it needs, or that the version already running cannot run beside.
- **Words people read:** planned or simulated behaviour described as working; the old name ("Social Lite") where people see it.
- **Tests:** one that would not catch the bug the change fixes, that claims another test's deliveries, that leaves things in
  the demo workspace, or that depends on the time of day.

Not style, naming, praise or a retelling of the diff. A finding you cannot give a failing case for is a question.

## Severity

- **P1**, must be fixed before the merge: a wrong result, lost data, a security gap, or a broken rule above.
- **P2**, should be fixed: real, but limited in reach.

## Not reviewed

Made by a tool, checked by its own test, or for reference only. The review lists what it left out.

- `**/pnpm-lock.yaml`
- `evidence/**`
- `docs/samples/**`
- `docs/queue/**`
- `docs/specs/**`
- `**/*.svg`
