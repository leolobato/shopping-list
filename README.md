<p align="center"><img src="docs/app-icon.png" alt="Shopping List app icon" width="160" /></p>

# Shopping List

A shared household shopping list styled after Apple Reminders: an iPhone app (also built for the Mac with Mac
Catalyst) and a small self-hosted Python server that keeps everyone in sync, imports recipes, and lets AI assistants
add to the list over MCP.

## Features

- One list per household, shared live between members (changes show up on other devices within a second).
- Quick add, check off, edit, reorder and move items; groups that collapse and delete in one go; Show/Clear Completed.
- Works offline: edits are queued on the device and sent when the server is reachable again.
- Passwordless sign-in: an email with a link and a 6-digit code. Others join by invite link or code.
- Share a recipe from Paprika (or any app that shares text or a link) to add its ingredients as a new group, with
  staples like salt and water skipped, or share/paste a plain list to add it line by line. Optional AI cleanup of
  ingredient names (Claude API).
- MCP server for Claude, ChatGPT, OpenClaw and other assistants ("add milk and eggs to the shopping list"), with OAuth
  sign-in or personal access tokens for headless agents.

## Architecture

- **App** (`ShoppingList/`, SwiftUI, iOS 16+, Mac Catalyst): `Auth/` sign-in and household set-up, `List/` the list
  screen, `Settings/` household, invites, staples, tokens and account, `Sync/` the offline store and sync engine.
- **Share Extension** (`ShareExtension/` + `Shared/`): sends a shared recipe or list to the server for a preview, then
  imports it. When offline it saves the share to the App Group outbox, which the app sends on next launch.
- **Server** (`server/`, Python, FastAPI + SQLite): REST API, live updates over SSE, recipe parsing, the MCP endpoint and
  its OAuth 2.1 server. See [`server/README.md`](server/README.md) for the API, configuration and security details.

The app sends each change as an operation (`POST /api/ops`) and keeps it queued until the server acknowledges it. The
server pings every connected device over SSE when the list changes, and the devices fetch the whole list again.

## Quick start: the server

The server ships as a Docker image (non-root, read-only root filesystem). It needs a domain with HTTPS in front of it
and an SMTP account for sign-in emails.

```sh
cd server
cp docker-compose.example.yml docker-compose.local.yml   # gitignored; fill in your domain, emails, SMTP, proxy IP
sudo mkdir -p /srv/shopping-list && sudo chown -R 10001:10001 /srv/shopping-list
SMTP_PASSWORD=… docker compose -f docker-compose.local.yml up -d --build
```

Then point your reverse proxy at it and check `https://<your-domain>/healthz`. The reverse proxy requirements, the
environment reference and email setup are in [`server/README.md`](server/README.md#self-hosting).

To try it locally without Docker or email (needs [uv](https://docs.astral.sh/uv/)):

```sh
ADMIN_EMAILS=you@example.com make server-run   # :8080, sign-in emails (with the code) printed to the log
```

## Building the app

Requires Xcode 26+ and [XcodeGen](https://github.com/yonaskolb/XcodeGen). The App Group (shared with the Share
Extension), the shared keychain group and associated domains need a paid Apple developer team.

1. Copy `Configuration/LocalSigning.xcconfig.example` to `Configuration/LocalSigning.xcconfig` (gitignored) and set:
   - `DEVELOPMENT_TEAM`: your team ID;
   - `APP_BUNDLE_ID`: your bundle ID (the Share Extension, App Group and keychain group are derived from it);
   - `SERVER_HOST`: your server's domain. The app talks to `https://$(SERVER_HOST)`, and sign-in and invite links
     (Universal Links) use the same domain.
2. Set the server's `APPLE_TEAM_ID` and `APP_BUNDLE_ID` to the same team and bundle ID, or sign-in links open in the
   browser instead of the app.
3. Use the Makefile:

```sh
make build                 # Debug build for the simulator
make test                  # unit tests (set TEST_DESTINATION for your machine)
make run                   # install and launch on the booted simulator
make ui-test               # Maestro flows in .maestro/ (set UI_TEST_SIMULATOR to a simulator UDID)
make device DEVICE=<udid>  # signed build on an iPhone
make mac                   # Mac Catalyst build, copied to /Applications
make open                  # open in Xcode
```

### Against a local server

```sh
ADMIN_EMAILS=you@example.com make server-run
make run XCODEBUILD_ARGS="SERVER_BASE_URL_OVERRIDE=http://localhost:8080"
```

Or set `SERVER_BASE_URL_OVERRIDE` in `LocalSigning.xcconfig` (see the example file: `//` starts a comment in xcconfig).
Plain `http` is allowed only for local addresses.

### UI tests

`make ui-test` runs the [Maestro](https://maestro.mobile.dev) flows in `.maestro/` on the simulator set by
`UI_TEST_SIMULATOR`, passing the built app's bundle ID as `APP_ID`. They launch the app with the DEBUG preview harness
(`-UIPreviewList`, `-UIPreviewSettings`), which shows sample data without signing in, so no server is needed.
`.maestro/signin/signin.yaml` signs in for real against a local server; its header explains how to run it.

## Connecting AI assistants (MCP)

The MCP endpoint is `https://<your-domain>/mcp` (Streamable HTTP). Two ways to authenticate:

- **OAuth** (Claude, ChatGPT, Claude Code on a machine with a browser): add the URL as a custom connector and sign in
  with your email when asked.
- **Personal access token** (headless agents such as OpenClaw, scripts, CI): open `https://<your-domain>/connect` in
  any browser, sign in, name the agent, and copy the token and the ready-made config it shows. Tokens are listed and
  revocable in the app under Settings.

```sh
claude mcp add --transport http shopping https://<your-domain>/mcp                                   # OAuth
claude mcp add --transport http shopping https://<your-domain>/mcp --header "Authorization: Bearer pat_…"
```

Per-client instructions and the tool list are in [`server/README.md`](server/README.md#mcp-server).

## Sharing a recipe or a list

From Paprika (or any app), tap Share and pick **Shopping List**. The preview shows the recipe name, which becomes the
group name, and its ingredients with staples unchecked. Tap **Add N Items** and the recipe appears on everyone's list as
a new group. If the server can't be reached, the share is saved and added the next time the app opens. Sign in to the
app first: the extension uses the app's session.

Only text with an "Ingredients" heading is read as a recipe. Any other shared text (a note, a few selected lines) is a
plain list: the preview says **New List** and every line becomes one item, exactly as written. Bullets, checkboxes and
numbers (`- `, `•`, `☐`, `- [ ]`, `1.`) are dropped, and a first line ending in `:` or starting with `#` becomes the
group name (otherwise "Shared List"). A link is read as a recipe web page only when it comes with at most one other
line, such as a page title. The app's **New Group from Text…** (in the list's `…` menu) does the same for pasted
text, without the server.

Paprika's share payload is undocumented, so both ends can keep copies of what they receive: in Debug builds, Settings →
Developer → *Save Share Captures*; on the server, `IMPORT_ARCHIVE=true` keeps raw payloads under `$DATA_DIR/imports/`
for 14 days.

## Security

- Sign-in is passwordless and rate limited; sessions, codes and tokens are stored only as SHA-256 hashes.
- Personal access tokens only reach the list, recipe and MCP endpoints; account and household management need an app
  session.
- The server enforces its own body limits, per-IP rate limits, security headers, and SSRF-safe recipe URL fetching.
  Per-IP limits depend on `FORWARDED_ALLOW_IPS` naming your reverse proxy: never set it to `*`.
- Keep secrets (SMTP password, Anthropic API key) in the environment, not in compose files.

Details: [`server/README.md`](server/README.md#security). Please report vulnerabilities through GitHub's private
vulnerability reporting rather than in a public issue.

## License

MIT. See [LICENSE](LICENSE).
