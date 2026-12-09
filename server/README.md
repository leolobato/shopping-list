# shopping-server

Backend for the household shopping list: REST API, SSE live updates, recipe import and an MCP server (with its own
OAuth 2.1 authorization server) for AI assistants. FastAPI + async SQLAlchemy + SQLite (WAL), single uvicorn worker.

## Develop

```sh
uv sync
uv run pytest
uv run ruff check
make -C .. server-run   # local server on :8080, data in server/.data
```

Migrations live in `src/shopping_server/migrations/` and run automatically at startup.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `PUBLIC_BASE_URL` | `http://localhost:8080` | Public HTTPS origin (links in emails, OAuth metadata) |
| `DATA_DIR` | `/data` | SQLite database (`shopping.db`) and imports |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_FROM` | - / 587 / - / - / - | Outgoing email for sign-in links. Port 465 uses implicit TLS, 587 requires STARTTLS, other ports use STARTTLS when offered. Without `SMTP_HOST`, emails are only logged |
| `ADMIN_EMAILS` | - | Comma-separated emails allowed to create a household (case-insensitive) |
| `SIGNUP_MODE` | `invite` | `invite`: only `ADMIN_EMAILS` create households, everyone else joins by invite. `open`: anyone signed in can create one |
| `ANTHROPIC_API_KEY` | - | Enables optional AI ingredient cleanup (`GET /api/household` reports `llm_available`) |
| `APPLE_TEAM_ID` / `APP_BUNDLE_ID` | - | Universal Links: `/.well-known/apple-app-site-association` lists `{APPLE_TEAM_ID}.{APP_BUNDLE_ID}` for `/auth/link/*` and `/invite/*` |
| `ALLOWED_HOSTS` | - | Extra `Host` header values accepted by `/mcp` (DNS-rebinding protection; others get 421). The `PUBLIC_BASE_URL` host and localhost are always allowed; add the name the proxy forwards if it rewrites `Host`. `host:*` allows any port |
| `ALLOWED_ORIGINS` | - | Extra browser `Origin`s accepted by `/mcp` (others get 403). Always allowed: the public origin, `http://localhost:*`, `https://claude.ai`, `https://chatgpt.com`. Requests without `Origin` (most MCP clients) are unaffected |
| `DEV_EMAIL_LOG` | `false` | Log emails (including the sign-in code and link) instead of sending them. Refused (startup error) with an https `PUBLIC_BASE_URL`, as is an https URL without `SMTP_HOST` |
| `IMPORT_ARCHIVE` | `false` | Keep raw recipe payloads under `$DATA_DIR/imports/` for 14 days (debugging; up to 5 MB each, 200 MB in all) |
| `SSE_PING_SECONDS` | `20` | SSE heartbeat interval |
| `GIT_COMMIT` | `unknown` | Set at image build time (not exposed over HTTP) |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Read by uvicorn (process env only, not `.env`): the reverse proxy's IP, whose `X-Forwarded-For` is trusted. **Never `*`** (the server refuses to start with it): see [Security](#security) |
| `EMAILS_PER_HOUR` / `EMAILS_PER_DAY` | `60` / `300` | Global caps on outgoing sign-in emails |
| `REGISTRATIONS_PER_IP_PER_HOUR` / `AUTHORIZE_PER_IP_PER_HOUR` | `10` / `60` | OAuth dynamic client registration and `/authorize` per client IP |
| `MAX_OAUTH_CLIENTS` | `1000` | Registered OAuth clients; further registrations are refused (clients without a grant are purged after 24 h) |
| `LLM_CALLS_PER_HOUSEHOLD_PER_DAY` | `50` | Claude API calls for ingredient cleanup; beyond it the rule-based parser is used |
| `MAX_ITEMS_PER_HOUSEHOLD` / `MAX_SSE_PER_USER` | `5000` / `10` | List size and open live-update connections per user |
| `MAINTENANCE_INTERVAL_SECONDS` | `3600` | Background purge of expired logins, OAuth requests, idle clients, limiter keys and old imports |

## Sign-in

`POST /api/auth/start {email, invite_code?}` answers 202 `{login_id}` (a secret identifying this sign-in) for every
address, known or not, and emails a 6-digit code plus a link to `{PUBLIC_BASE_URL}/auth/link/<token>` (a Universal
Link), with the time of the request. `POST /api/auth/resend {login_id}` ("Send again") emails a fresh code and link for
that sign-in and retires its earlier unused emails, so only the newest one works (other sign-ins for the same address are
untouched); it answers 410 once the sign-in is finished or unknown. Finish with `POST /api/auth/verify` (`{email, code}` or `{link_token}`): a session is only ever issued to whoever
holds the code or the link. Opened in a browser instead of the app, the link page approves nothing and shows no code; it
says to open the email on the device that is signing in, or to type the code into the app. `POST /api/auth/poll` (the
old "approve in the browser, the app polls" flow) answers `410 {"status": "expired"}`.

`email` must be a single plain address (no display name, list or whitespace; the OAuth form uses the same validator).
Codes and links expire after 1 hour; 5 wrong codes lock a code, and 10 wrong codes for an email within 24 h (across
all its sign-ins, persisted) block code sign-in for that email until the window passes (the link still works). Sign-in
emails (starts and resends) are limited to 8 per mailbox (`+tags` ignored) and 20 per IP (IPv6 per /64) per hour, plus
the global email caps, and a resend waits 30 s after the last email to the same mailbox. A refused send is never silent:
it answers `429 {"detail": "…", "retry_after": <seconds>}` with a `Retry-After` header (the same for every address, so it
reveals nothing about accounts). If the SMTP server fails, the answer is `503 {"detail": "Couldn't send the email. Try
again in a moment."}`, the failure is logged, and nothing is counted against the limits (a failed resend leaves the
previous email valid).

App sessions expire after 90 days without use. `GET /api/sessions` lists the user's signed-in devices (`current` marks
the caller), `DELETE /api/sessions/{id}` signs one out and `POST /api/sessions/revoke-others` signs out every other device
(`{"revoked": n}`).

Personal access tokens (`pat_…`) are accepted on `/api/list`, `/api/ops`, `/api/events`, `/api/recipes/*`, `GET /api/me`,
`/api/auth/logout` and `/mcp` only; account, household, invite, member, token, connection and session management need an
app session (PATs get 403). A user can create at most 10 tokens per rolling 24 h (429 with `retry_after`; revoked ones
count) and hold at most 25 live ones (409), whether from the app (`POST /api/tokens`) or from `/connect`.

## MCP server

Streamable HTTP endpoint: `https://<domain>/mcp` (stateless). Every call needs `Authorization: Bearer <token>`, either
an OAuth access token (clients that support OAuth sign in through the browser) or a personal access token `pat_…`
created at `https://<domain>/connect` or in the app under Settings → Connections. App session tokens are not accepted on `/mcp`, and OAuth tokens are
not accepted on `/api/*`.

Tools (all act on the caller's household; items and groups can be named instead of passing ids; ambiguous names
return an error listing the candidates):

| Tool | What it does |
|---|---|
| `get_list` | The list as text (`Root:` items, then each group) plus structured content; `include_completed` shows checked items |
| `add_items` | Add `[{text, note?}]` to the root or to `group` (created if no group has that exact name) |
| `check_items` / `uncheck_items` | Mark items bought / not bought |
| `update_item` | Change text, note (`""` clears) and/or group (`""` moves to the root) |
| `remove_items` | Delete items |
| `create_group` / `rename_group` / `delete_group` | Manage groups (`delete_group` deletes its items) |
| `clear_completed` | Delete all checked items (groups stay) |
| `add_recipe` | New group from `name` + newline `ingredients` text and/or a recipe `url`; staples skipped unless `skip_staples=false` |

Writes go through the same service as the app, so changes appear on phones immediately.

### OAuth

The server is its own OAuth 2.1 authorization server (MCP authorization spec): dynamic client registration
(`/register`), authorization code + S256 PKCE (`/authorize`, `/token`), rotating refresh tokens (presenting a rotated
refresh token again revokes the connection), RFC 7009 revocation (`/revoke`), RFC 8414 metadata at
`/.well-known/oauth-authorization-server`, RFC 9728 protected-resource metadata at
`/.well-known/oauth-protected-resource` and `/.well-known/oauth-protected-resource/mcp`, RFC 9207 `iss` in the
authorization response, and RFC 8707 `resource` (must be the `/mcp` URL or the origin). A `401` from `/mcp` carries
`WWW-Authenticate: Bearer resource_metadata="https://<domain>/.well-known/oauth-protected-resource/mcp"`.

OAuth requires an https `PUBLIC_BASE_URL` (or `http://localhost` / `http://127.0.0.1` for development). With a plain
http LAN address the OAuth endpoints are disabled (a warning is logged) and `/mcp` accepts personal access tokens only.

Public clients (`token_endpoint_auth_method: none`) and confidential ones are both accepted. Redirect URIs must be
`https://…` or loopback `http://localhost:<port>/…` / `http://127.0.0.1:<port>/…` (any port matches, RFC 8252).

Signing in: the browser lands on `/oauth/login`, the user enters their email, and gets an email with a 6-digit code and
a `/oauth/link/<token>` link (a plain web link, never opened by the app). The code page has a *Send again* button (same
limits and 30 s cooldown as the app; only the newest email works). Pending requests last 1 hour. The pending request is bound to the browser
that started it (a cookie) and never moves: the link only continues in that browser, and anywhere else it says to open
it there: anywhere else it says the sign-in was started in a different browser and to type the code from the email in
that window (the code typed into the starting browser covers reading the email on another device).
Either one leads to the consent page, which shows the client as an *unverified app* (every client is dynamically
registered, so its name is self-declared and cut to 60 characters) next to the host it redirects to. Users who are not
in a household yet are told to create or join one in the app first.

Registration (`/register`) bodies are capped at 16 KB; only the name (200 chars), up to 10 redirect URIs (2000 chars
each), grant/response types, auth method and the SHA-256 of the client secret are stored. A client with no
live grant (never authorised, or every connection revoked in the app) is deleted 24 h after registering; the connector
then has to be added again (it re-registers). Access tokens last 1 hour; refresh tokens 60 days. Connections are listed (and can be
revoked) in the app, or via `GET`/`DELETE /api/connections`.

### Connecting clients

Two ways in:

- **Agents on a server or without a browser (OpenClaw, scripts, CI): get a token at `https://<domain>/connect`.**
  Recommended for headless machines, which can't finish OAuth's `localhost` redirect. In any browser (a phone is fine),
  sign in with your email and the 6-digit code, name the agent, and the next page shows a personal access token once,
  with ready-to-paste OpenClaw and Claude Code config, a generic "MCP URL + Authorization header" line, and a paragraph
  to paste to the agent. The token belongs to your account and acts on your household's list only (same scope as any
  PAT); it appears in the app under Settings → Access Tokens, where you can revoke it. The app links to `/connect` from
  Settings → Connections → *Connect an Agent…*, and the OAuth sign-in page from its footer. The flow is bound to the
  browser that started it (the emailed link only continues there), forms carry CSRF tokens, the token page is
  `Cache-Control: no-store` / `Referrer-Policy: no-referrer`, and the token never appears in a URL; reloading the page
  doesn't show it again.
- **Desktop agents with a browser (Claude, ChatGPT, Claude Code on your machine): OAuth.** Add the MCP URL and sign in
  when asked.

**Claude (claude.ai and Claude Desktop):** Settings → Connectors → *Add custom connector*, URL `https://<domain>/mcp`,
leave the OAuth client fields empty, then *Connect* and sign in with your email. Connectors added on claude.ai are also
available in Claude Desktop and the mobile apps.

**Claude Code:**

```sh
# OAuth: run /mcp inside Claude Code and choose "Authenticate" to sign in in the browser
claude mcp add --transport http shopping https://<domain>/mcp

# or a personal access token from https://<domain>/connect (no browser on this machine)
claude mcp add --transport http shopping https://<domain>/mcp --header "Authorization: Bearer pat_…"
```

**ChatGPT:** Settings → Apps & Connectors → Advanced settings → enable *Developer mode*, then *Create* a connector with
the URL `https://<domain>/mcp` and authentication *OAuth*. Custom MCP connectors depend on the ChatGPT plan (confirmed
for Business/Enterprise/Edu; check whether developer mode is offered on Plus/Pro). ChatGPT asks for confirmation
before write actions.

**OpenClaw:** get a token at `https://<domain>/connect` (recommended: OpenClaw usually runs headless) and add it to the
config; the token page shows this block filled in. The transport must be explicit (it defaults to SSE):

```json5
{
  mcp: {
    servers: {
      shopping: {
        url: "https://<domain>/mcp",
        transport: "streamable-http",
        headers: { Authorization: "Bearer ${SHOPPING_PAT}" },
        // or, on a machine with a browser, instead of headers: auth: "oauth"
      },
    },
  },
}
```

Then check it with `openclaw mcp doctor`.

**Testing locally:** `npx @modelcontextprotocol/inspector`, transport *Streamable HTTP*, URL
`http://localhost:8080/mcp`, header `Authorization: Bearer pat_…` (or the inspector's OAuth flow; with
`DEV_EMAIL_LOG=true` the sign-in code is printed in the server log).

## Self-hosting

The server is meant to run as one container behind a TLS-terminating reverse proxy (nginx, Caddy, Traefik, a NAS's
built-in proxy, …) on its own domain, for example `https://list.example.com`.

### Run with Docker

`docker-compose.example.yml` is a hardened starting point: read-only root filesystem, `/tmp` tmpfs for uploads, all
capabilities dropped, no-new-privileges, 512 MB / 200 pids, data mounted at `/data`. Copy it to
`docker-compose.local.yml` (gitignored), fill in your values, and start it:

```sh
cp docker-compose.example.yml docker-compose.local.yml
sudo mkdir -p /srv/shopping-list && sudo chown -R 10001:10001 /srv/shopping-list
SMTP_PASSWORD=… docker compose -f docker-compose.local.yml up -d --build
```

The image runs as uid/gid 10001 and nothing fixes ownership at runtime, so the data directory must be writable by
10001 before the first start (the `chown` above). The SQLite database (`shopping.db`) lives there: back that directory
up. Migrations run automatically at startup. Pass `--build-arg GIT_COMMIT=$(git rev-parse --short HEAD)` to `docker
build` to record the commit.

Keep secrets out of the compose file: `SMTP_PASSWORD` and `ANTHROPIC_API_KEY` come from the environment (or a `.env`
file next to the compose file, which is gitignored). See [Configuration](#configuration) for every variable. The ones
you must set for a public deployment:

- `PUBLIC_BASE_URL` (`https://list.example.com`) and `ALLOWED_HOSTS` (`list.example.com`).
- `ADMIN_EMAILS`: who may create a household; with `SIGNUP_MODE=invite` everyone else joins by invite.
- `SMTP_*`: an https `PUBLIC_BASE_URL` without `SMTP_HOST` refuses to start.
- `FORWARDED_ALLOW_IPS`: your reverse proxy's address (below).
- `APPLE_TEAM_ID` / `APP_BUNDLE_ID`: for sign-in and invite links to open the app (below).

`make server-deploy` (from the repository root) is an optional shortcut that runs `$(DEPLOY_CMD)` in `server/`. The
default wraps the maintainer's personal deploy script, which isn't part of this repository; set it to your own command,
for example `make server-deploy DEPLOY_CMD="docker compose -f docker-compose.local.yml up -d --build"`.

### Email

Sign-in codes and links go out over SMTP, so any provider works (Resend, Postmark, Mailgun, Amazon SES, your own
mail server). Port 465 uses implicit TLS, 587 requires STARTTLS. With [Resend](https://resend.com), after verifying your
sending domain:

```yaml
SMTP_HOST: smtp.resend.com
SMTP_PORT: "587"
SMTP_USER: resend
SMTP_PASSWORD: ${SMTP_PASSWORD}   # the Resend API key
SMTP_FROM: "Shopping List <list@example.com>"
```

`DEV_EMAIL_LOG=true` prints emails (with the code) to the log instead of sending them; it is for local development only
and is refused with an https `PUBLIC_BASE_URL`.

### Reverse proxy

- Terminate TLS (and set HSTS) for your domain, and route the **whole origin** to the container, including
  `/.well-known/*` at the root (OAuth metadata and the Apple app-site-association file), `/authorize`, `/token`,
  `/register`, `/revoke`, `/oauth/*`, `/connect`, `/auth/*`, `/invite/*` and `/mcp`.
- Append the client address to `X-Forwarded-For` and set `X-Forwarded-Proto: https`.
- Set `FORWARDED_ALLOW_IPS` to the proxy's address **as the container sees it** (for a proxy on another machine, its
  LAN address; for one on the same Docker network, its container address). **Never `*`**: see [Security](#security).
- Disable response buffering for `/api/events` (SSE) and `/mcp` (Streamable HTTP answers with `text/event-stream`);
  the app also sends `X-Accel-Buffering: no` on `/api/events`. Use long read timeouts (minutes) for `/api/events`;
  the server sends a heartbeat every `SSE_PING_SECONDS`.
- Allow request bodies of at least 16 MB on `/api/recipes/*` (recipe archives); the app enforces its own per-path
  limits.
- Pass the `Authorization` header through unchanged, and keep the original `Host` (or list the forwarded one in
  `ALLOWED_HOSTS`), otherwise `/mcp` answers 421.

After deploying, check `https://<domain>/healthz`, `https://<domain>/.well-known/oauth-authorization-server`,
`https://<domain>/.well-known/oauth-protected-resource/mcp`, and that `curl -i -X POST https://<domain>/mcp` returns
`401` with a `WWW-Authenticate` header.
Then sign in once from a phone on mobile data and check the container log (`docker logs shopping-list`): uvicorn's access
lines must show your phone's public IP, not the proxy's address or a Docker bridge address like `172.17.0.1`. If they
show the bridge gateway, Docker's userland proxy is rewriting the source address and every user shares one rate-limit
bucket: fix the port publishing (iptables NAT keeps the source address) rather than widening `FORWARDED_ALLOW_IPS`.

### Universal Links and the iOS app

Sign-in links (`/auth/link/*`) and invites (`/invite/*`) open the app only when the server's
`/.well-known/apple-app-site-association` names the exact app build: set `APPLE_TEAM_ID` and `APP_BUNDLE_ID` to the
`DEVELOPMENT_TEAM` and `APP_BUNDLE_ID` the app was built with (`Configuration/LocalSigning.xcconfig`, see the
[root README](../README.md#building-the-app)), and build the app with `SERVER_HOST` set to your domain. Without them the
links open in the browser, and the 6-digit code still works.

## Security

The server sits behind a reverse proxy that terminates TLS, sets HSTS, appends the peer it saw to `X-Forwarded-For` and
sets `X-Forwarded-Proto`. Proxies often can't apply per-path body or rate limits, so the app does:

- **Client IPs**: uvicorn's proxy-headers middleware trusts `X-Forwarded-For` only from `FORWARDED_ALLOW_IPS` and then
  takes the rightmost address that isn't trusted. With `FORWARDED_ALLOW_IPS=192.0.2.10` (the proxy) a request where
  the client sent `X-Forwarded-For: 1.2.3.4` arrives as `1.2.3.4, <client>` and is keyed on `<client>` (tested).
  **Never use `*`**: it makes uvicorn take the leftmost, client-supplied address, so anyone can pick their own
  rate-limit key; the server refuses to start with it. IPv6 clients are keyed by their /64.
- **Body limits** (413, chunked bodies counted too): 16 KB on `/register`, `/token`, `/revoke`; 16 MB on
  `/api/recipes/*`; 1 MB on `/api/ops` (an offline batch of 200 ops) and `/mcp`; 64 KB everywhere else.
- **Rate limits** (in memory, single worker; stale keys purged hourly): sign-in emails per mailbox / IP with a 30 s
  resend cooldown, global email caps, `/register` 10 and `/authorize` 60 per IP per hour, LLM cleanup 50 calls per
  household per day, 10 SSE streams per user. Refusals are 429 with `retry_after` / `Retry-After`. Personal access tokens
  (persisted counts): 10 created per user per day, 25 live per user.
- **Recipe parsing** runs in a worker thread on bounded input: text up to 256 KB (413 above), lines cut to 1000
  characters, at most 200 lines per recipe or list (and 200 ingredients per import); Paprika zips up to 50 stored or
  deflated entries sharing a 20 MB decompression budget. Only recipes up to 150 lines / 10 000 characters go to the LLM.
- **URL fetches** (recipe pages): http/https on ports 80/443 only; every hop's host is resolved, every address must be
  public (IPv4-mapped, NAT64, 6to4 and Teredo forms unwrapped), and the connection is pinned to the vetted address (TLS
  SNI and `Host` stay the hostname), so DNS rebinding can't redirect it. 15 s overall, 2 MB, 5 redirects. Errors are
  generic ("Couldn't fetch that page").
- **Responses**: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` on
  everything, plus a strict CSP with `frame-ancestors 'none'` on HTML. No `/docs`, `/redoc` or `/openapi.json`;
  `/healthz` returns only `{"ok": true}`.
- **Data**: secrets (session tokens, codes, links, client secrets) are stored as SHA-256 hashes only. A household holds
  at most 5000 items and 1000 groups. Removing a member (or leaving) revokes the invites they created. Any member may
  change household settings, including AI cleanup: there are no admin roles, and its cost is capped per household.
