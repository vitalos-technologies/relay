# Relay: your steps after the 3 December 2026 approvals

You approved every open item on 3 December 2026. The build side is done: decisions D35–D37 are in
[DECISIONS.md](../DECISIONS.md), and the code and deployment kit are on the branch. This page lists **only what you do**,
in order, with exact values. Payments are always yours. Nothing here has been paid for or submitted.

Domain used throughout: `relay.vitalos.co.uk` (sign-in `auth.relay.vitalos.co.uk`, media `media.relay.vitalos.co.uk`).
If you choose another domain, replace it everywhere below.

**Order:** 1 tags (5 min) → 2 hosting (about an hour) → 3 email → 4 privacy and terms pages → 5 network apps → 6 business
apps → 7 AI → 8 logo (optional).

---

## 1. Version tags (v2.0.0, v3.0.0, v3.1.0)

From any machine with push access (not the build environment, which can't push tags):

```sh
git clone https://github.com/vitalos-technologies/relay.git relay-tags && cd relay-tags
git tag -a v2.0.0 4815af8 -m "Relay V2: security and multi-team"
git tag -a v3.0.0 95f8e34 -m "Relay V3: redesign, analytics, ten networks, content sources, MCP"
git tag -a v3.1.0 78bd026 -m "Relay V3.1: performance and resilience"
git push origin v2.0.0 v3.0.0 v3.1.0
```

Check: `git ls-remote --tags origin` lists the three tags. All three commits are on `main`.
Optional later tags are in [FINAL_ACTIVATION_CHECKLIST.md §0.2](../FINAL_ACTIVATION_CHECKLIST.md#0-only-you-can-do-this).
Tag v4.0.0 and later only after the release branch is merged into `main` with a merge commit, not a squash. A squash
would leave those commits off `main`.

## 2. Hosting: ARM build on the shared Oracle VM (small-disk mode)

Follow [runbooks/oracle-vm-deployment.md](../runbooks/oracle-vm-deployment.md), section **"0. Small-disk install"**.
In short:

1. Get branch `claude/needs-you-approved-g8nyno` merged into `main` with a merge commit. It holds everything since
   V3.5, and the ARM image workflow can only be started from `main`. Say "open the PR" and the build lead opens it.
2. GitHub → Actions → **Oracle VM images (arm64)** → **Run workflow**. It is free because the repository is public,
   and it takes about 15–25 minutes. The summary shows the image tag.
3. On the VM, run the dry run and then the install, with the downloaded tar. The commands are in the runbook.
4. DNS (yours): three A records, `relay`, `auth.relay` and `media.relay`, pointing at the VM's public address.
   If other sites on the VM already serve HTTPS, ports 80 and 443 are already open. **No firewall change is made or
   needed**.
5. Name the first platform operator straight after the install (runbook §8). From then on, only platform operators
   can change server settings in **Setup** (D35).

Shared-VM rules the kit follows: everything stays in Docker project `relay`. Its ports bind to `127.0.0.1` only, and
the dry run refuses ports that are already in use. Other projects' containers are never touched, and no firewall
ports are opened. The VM builds nothing: the images, including the sign-in server, arrive as one compressed file,
which is deleted afterwards. Two deployed versions are kept, plus 3 days of backups.

## 3. Email (SMTP)

Relay refuses to start in production without it. Sign-in emails need it too, because sign-in is passwordless.

1. Pick a transactional email provider with a UK/EU region and a free or low tier. **You sign up and pay.**
2. Verify the sending domain `relay.vitalos.co.uk` (or `vitalos.co.uk`) with the provider's SPF and DKIM records.
   DMARC is recommended.
3. Create SMTP credentials on port **587** (Oracle blocks port 25).
4. On the VM, add the two variables to `/opt/relay/.env.production`: `SMTP_URL` and `EMAIL_FROM` (for example
   `Relay <no-reply@relay.vitalos.co.uk>`). Then run `sudo infra/oracle/update.sh --restart`.
5. Use the same details for the sign-in server: Keycloak realm → Email (runbook §7). Then run
   `sudo infra/oracle/admin.sh passwordless` (runbook §7a).

## 4. Privacy notice, terms and support email (needed before any app review)

Meta, Google, TikTok, LinkedIn and Pinterest all reject an app without a public privacy policy URL. No legal pages
exist yet ([checklist §11](../FINAL_ACTIVATION_CHECKLIST.md#11-legal-pages-and-policies)).

- Publish a privacy notice and terms (your text, or your lawyer's). Then set their links and the support email in
  **Platform → Marketing**.
- The URLs you will paste into every app below:
  - privacy: `https://relay.vitalos.co.uk/<your privacy path>`
  - terms: `https://relay.vitalos.co.uk/<your terms path>`
  - data deletion (Meta): `https://relay.vitalos.co.uk/api/meta/data-deletion`
- App icon: use `docs/brand/logo/` (1024 × 1024 PNG export of the mark).

## 5. Network apps

Use one **designated test account** per network for the review videos and the first live post. Never use a real
business channel. After you create each app, enter its keys in Relay → **Setup → ‹network›** (secrets are write-only).
Never put them in chat or in the repository.

### 5.1 Meta (Facebook, Instagram, Messenger)

| Setting | Value |
|---|---|
| Where | developers.facebook.com → Create app → type **Business**, linked to the Vitalos Business portfolio |
| Products | Facebook Login for Business, Instagram (Graph API), Webhooks; Messenger only if you want the Inbox |
| Valid OAuth redirect URIs | `https://relay.vitalos.co.uk/api/oauth/facebook/callback` and `https://relay.vitalos.co.uk/api/oauth/instagram/callback` |
| Deauthorize callback | `https://relay.vitalos.co.uk/api/meta/deauthorize` |
| Data deletion request URL | `https://relay.vitalos.co.uk/api/meta/data-deletion` |
| Webhook (Inbox) | `https://relay.vitalos.co.uk/api/webhooks/meta`. The verify token is the `META_WEBHOOK_VERIFY_TOKEN` you set on the VM. Page fields: `messages`, `message_echoes`, `message_edits`, `message_deliveries`, `message_reads`, `feed`. Instagram fields: `messages`, `comments` |
| Permissions for App Review, publishing | `pages_show_list`, `pages_manage_posts`, `pages_read_engagement`, `business_management`, `instagram_basic`, `instagram_content_publish` |
| Insights | `read_insights`, `instagram_manage_insights`, then set `META_REQUEST_INSIGHTS=true` |
| Inbox (optional at launch) | `pages_messaging`, `pages_manage_engagement`, `pages_read_user_content`, `instagram_manage_messages`, `instagram_manage_comments`, Human Agent, then set `META_REQUEST_INBOX=true` and `META_HUMAN_AGENT_APPROVED=true` |
| Relay Setup | `META_APP_ID`, `META_APP_SECRET` |

Steps: complete **Business Verification** for Vitalos Technologies first, because it takes the longest. Then record one
screencast per permission: connect the test Page, then publish, read insights or reply. Submit App Review. Reconnect
the test accounts after approval.

### 5.2 Threads

| Setting | Value |
|---|---|
| Where | developers.facebook.com → Create app → use case **Access the Threads API** |
| Redirect callback | `https://relay.vitalos.co.uk/api/oauth/threads/callback` |
| Uninstall callback URL | `https://relay.vitalos.co.uk/api/threads/uninstall` |
| Delete callback URL | `https://relay.vitalos.co.uk/api/threads/data-deletion` |
| Permissions | `threads_basic`, `threads_content_publish`, `threads_manage_insights`; for the Inbox, also `threads_read_replies`, `threads_manage_replies` |
| Relay Setup | `THREADS_APP_ID`, `THREADS_APP_SECRET` |

Steps: add the test account as a Threads tester, check that one post publishes, then submit App Review.

### 5.3 X ✱ (paid: you buy the credits)

| Setting | Value |
|---|---|
| Where | console.x.com → Project → App |
| Type | Web App, **confidential client**, OAuth 2.0 |
| Callback URI | `https://relay.vitalos.co.uk/api/oauth/x/callback` |
| Website | `https://relay.vitalos.co.uk` |
| Scopes Relay asks for | `tweet.read tweet.write users.read media.write offline.access` |
| Relay Setup | `X_CLIENT_ID`, `X_CLIENT_SECRET` |

**Payment (yours):** in console.x.com → Billing, buy pay-per-use credits and **set a monthly spending limit first**.
A small starting amount covers the test canary. Then set the workspace caps `x_monthly_writes` and
`x_monthly_reads` in Relay (Operations → Usage) so that Relay stops before the limit.

### 5.4 TikTok

| Setting | Value |
|---|---|
| Where | developers.tiktok.com → Manage apps → Connect an app |
| Products | Login Kit, Content Posting API (enable **Direct Post**) |
| Redirect URI | `https://relay.vitalos.co.uk/api/oauth/tiktok/callback` |
| Scopes | `user.info.basic`, `video.publish`, `video.upload`, `video.list` |
| URL properties | verify `https://media.relay.vitalos.co.uk/` (domain or URL prefix), so photo posts can be pulled |
| Terms and privacy | your URLs from step 4 |
| Relay Setup | `TIKTOK_CLIENT_KEY`, `TIKTOK_CLIENT_SECRET` |

Steps: submit the app for review with a demo video. Then apply for the **Direct Post audit**, describing Relay
truthfully. After approval, set `TIKTOK_DIRECT_POST_AUDITED=true`. Until then, posts are private (`SELF_ONLY`), limited
to 5 creators a day.

### 5.5 YouTube (Google)

| Setting | Value |
|---|---|
| Where | console.cloud.google.com → new project "Relay" (no billing needed) |
| APIs | YouTube Data API v3, YouTube Analytics API |
| OAuth consent screen | External; app name Relay; your support email; authorised domain `vitalos.co.uk`; privacy and terms URLs |
| OAuth client | Web application; redirect URI `https://relay.vitalos.co.uk/api/oauth/youtube/callback` |
| Scopes to verify | `youtube.upload`, `youtube.readonly`, `yt-analytics.readonly`, `youtube.force-ssl` |
| Relay Setup | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |

Steps: add the test channel's Google account as a test user, then upload one **private** video. Submit for
verification with a demo video showing every scope in use. Google checks domain ownership in Search Console.

The same project can hold the optional "Continue with Google" sign-in client (runbook §7a) and the Drive/Docs content
client (checklist §5).

### 5.6 LinkedIn

| Setting | Value |
|---|---|
| Where | linkedin.com/developers → Create app, linked to the **Vitalos Technologies** company page (a Page admin approves it) |
| Products | Share on LinkedIn, Sign In with LinkedIn using OpenID Connect; then request **Community Management API** |
| Redirect URL | `https://relay.vitalos.co.uk/api/oauth/linkedin/callback` |
| Relay Setup | `LINKEDIN_CLIENT_ID`, `LINKEDIN_CLIENT_SECRET`; after Community Management approval, set `LINKEDIN_ORGANIZATIONS=true` |

Steps: check the app on the Settings tab. Post as the test member. Then fill in the Community Management access form.
Organisation posting and all LinkedIn analytics need it.

### 5.7 Pinterest

| Setting | Value |
|---|---|
| Where | developers.pinterest.com → My apps → Connect app (business account) |
| Redirect URI | `https://relay.vitalos.co.uk/api/oauth/pinterest/callback` |
| Relay Setup | `PINTEREST_APP_ID`, `PINTEREST_APP_SECRET` |

Steps: trial access works straight away (sandbox Pins on a test board). Record the OAuth flow and a Pin being
created, then request **Standard access**. After approval, set `PINTEREST_ACCESS_TIER=standard`.

## 6. Integration accounts (sign-ups and any payment are yours)

Every redirect is `https://relay.vitalos.co.uk/api/connectors/oauth/<app>/callback`. Relay also shows each exact URL
in **Business apps → ‹app›** to platform operators.

| App | Where | Settings | Relay Setup |
|---|---|---|---|
| WhatsApp Business ✱ | Meta Business → WhatsApp Manager (same Meta app) | Business verification; register a number; **add a payment method (yours)**; system-user token; webhook field `messages` → `https://relay.vitalos.co.uk/api/connectors/webhooks/whatsapp`; submit message templates | Settings → Inbox → Channels |
| Google Business Profile | Google Cloud (Relay project) → request **Business Profile API access** (quota is 0 until granted) | OAuth client, redirect `…/api/connectors/oauth/google_business_profile/callback`; optional Pub/Sub ✱ push to `…/api/connectors/webhooks/google_business_profile` | `GBP_CLIENT_ID`, `GBP_CLIENT_SECRET` (+ `GBP_PUBSUB_AUDIENCE`, `GBP_PUBSUB_SERVICE_ACCOUNT`) |
| Asana | app.asana.com/0/my-apps → Create app | Redirect `…/api/connectors/oauth/asana/callback`; scopes `tasks:read`, `tasks:write`, `projects:read`, `users:read`, `webhooks:write`, `workspaces:read` | `ASANA_CLIENT_ID`, `ASANA_CLIENT_SECRET` |
| monday.com | monday.com → Developers → Build app | OAuth redirect `…/api/connectors/oauth/monday/callback`; copy the signing secret | `MONDAY_CLIENT_ID`, `MONDAY_CLIENT_SECRET`, `MONDAY_SIGNING_SECRET` |
| HubSpot | developers.hubspot.com → public app | Redirect `…/api/connectors/oauth/hubspot/callback`; webhooks `ticket.propertyChange`, `ticket.deletion` → `…/api/connectors/webhooks/hubspot` | `HUBSPOT_CLIENT_ID`, `HUBSPOT_CLIENT_SECRET` |
| Slack | api.slack.com/apps → Create app | Bot scopes `chat:write`, `channels:read`, `groups:read`; redirect `…/api/connectors/oauth/slack/callback`; Interactivity URL `…/api/connectors/webhooks/slack` | `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET`, `SLACK_SIGNING_SECRET` |
| Mailchimp | Mailchimp → Account → Extras → Registered apps | Redirect `…/api/connectors/oauth/mailchimp/callback` | `MAILCHIMP_CLIENT_ID`, `MAILCHIMP_CLIENT_SECRET` (+ optional `MAILCHIMP_WEBHOOK_SECRET`) |

## 7. AI provider key and budget ✱

1. In your AI provider's console, create an API key for Relay. **Set a monthly spend limit there first (yours).**
2. In Relay **Setup → AI**, paste the key (write-only).
3. On the VM, set `AI_MODEL` in `/opt/relay/.env.production` (D32). Optionally also set `AI_MODEL_PRICES`. Then run
   `sudo infra/oracle/update.sh --restart`.
4. In **Platform → Plans**, check the per-plan AI allowances. Relay stops at the workspace token budget even if the
   provider limit is higher.

## 8. Master SVG logo (optional)

A traced master set is already live (`docs/brand/logo/`). If your designer's original vector exists, add it to that
folder with the same file names and ask the build lead to regenerate the icons.

---

✱ = paid. You make every payment. Relay never triggers a charge.
