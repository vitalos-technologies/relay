---
name: verify
description: Prove that a change works by using it, not only by its unit tests. Use before you call any change done, commit it, mark a pull request ready or tell someone it's fixed; also when asked to check, try out, test end to end or take screenshots.
---

# Verify

Tests say the code does what you wrote. This says it does what was asked. Do it after the last edit, on the thing itself.

1. **Say what would prove it**, in one line, before you run anything. Take it from the request, not from your diff.
2. **Start Relay on demo data** (Docker, Node 22 and pnpm; no account or key needed, every destination is simulated):

   ```bash
   # .env with two secrets made up on the spot
   node -e "const c=require('crypto'),f=require('fs'),k=()=>c.randomBytes(32).toString('base64');f.writeFileSync('.env',f.readFileSync('.env.example','utf8').replace(/^SESSION_SECRET=.*/m,'SESSION_SECRET='+k()).replace('REPLACE_WITH_BASE64_32_BYTE_KEY',k()))"
   pnpm install
   ./scripts/dev.sh --detach        # Postgres, storage, Keycloak, mail; migrations; demo data; worker; web on port 3000
   ```

   Sign in as `owner@demo.social-lite.test`, password `socialite-demo`, with the code from
   `npx tsx scripts/demo-totp.ts owner`; `editor@`, `approver@`, `viewer@` and `guest@` need no code (`README.md` has them all).
3. **For journeys and pictures use a production build.** The development server compiles each page on its first visit and
   takes over 4 GB, so the journeys run out of time on a small machine:

   ```bash
   ./scripts/stop.sh                # if port 3000 still answers, also end the `next-server` started from this checkout
   pnpm build                       # about 5 minutes
   set -a; . ./.env; set +a
   DATABASE_URL="$WORKER_DATABASE_URL" node apps/worker/dist/main.mjs > .data/logs/worker.log 2>&1 &
   pnpm --filter @social-lite/web start > .data/logs/web.log 2>&1 &
   curl localhost:3000/api/ready    # "ready", with every migration applied
   ```
4. **Use the part you changed:**

   | You changed | Do this |
   | --- | --- |
   | A screen | `node scripts/ux-shots.mjs /tmp/relay-shots overview planner-week create connections` (with `.env` loaded): both themes, 1440 and 390 wide, and it says when a page scrolls sideways. The names are the `SCREENS` list in that file; always name a folder outside the repository. Inbox, integrations, listening, admin and collaboration have a `scripts/*-shots.mjs` of their own |
   | Publishing, approvals, retries | `pnpm test:e2e publishing.spec.ts --project desktop`, then the post's own page: each destination says what happened, and nothing simulated reads as published. In **Connections** a simulated account can be told to fail |
   | A form, a click, a sign-in | the spec of that area in `tests/e2e` (`security`, `inbox`, `collaboration`, `admin`…), and a new one for what you added |
   | Who may do what | the same page and the same request as `viewer@`, as `guest@`, and as `owner@other.social-lite.test`: another workspace's ID must answer 404 |
   | Email | do what sends it and read it at `http://localhost:8025` |
   | A job or the worker | do what starts it and follow it in `.data/logs/worker.log`; then stop the worker half-way and start it again |
   | A network's adapter | `pnpm test:contracts`. Never a real account: that is a step for the owner |
   | A migration | `pnpm db:migrate` on the demo database, then again (nothing to do), and on an empty one: `npx vitest run --project integration tests/integration/schema.test.ts` |
   | A workflow | a pull request that touches it runs it; read the job's log to the end, not its tick |

   The browser tests write their pictures into `evidence/e2e`, which is in git: `git checkout -- evidence` unless they are the
   point of the change. If you interrupt them, a simulated account can stay set to fail; run
   `pnpm test:e2e publishing.spec.ts --project desktop -g "partial failure"` once, which puts it back.
5. **Try to break it once:** an empty workspace (`E2E Onboarding`), a very long text, a slow or refused destination, a second
   click, another role, the night the clocks change.
6. **Compare with step 1.** Look at the picture or the output yourself. A clean exit isn't proof, and neither is a page you
   didn't open.
7. **If it's wrong,** fix it, build again and start at step 4.

When you are done: `./scripts/stop.sh --infra`, and leave `apps/web/next-env.d.ts` out of your commit if only a build changed it.

Write in the pull request what you ran and what you saw, and name what you couldn't check here and who can. Never check on a
live account or with a real key.
