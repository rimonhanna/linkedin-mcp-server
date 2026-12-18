# Server deploy (streamable-http behind nginx, Microsoft sign-in)

One LinkedIn session, many people. Calls run one at a time and share the
account's rate budget, however many clients connect. Everyone signs in with
Microsoft (Azure / Entra ID), only the addresses in `OAUTH_ALLOWED_EMAILS` get
in, and every tool call is recorded with who made it.

## 1. Server (any Ubuntu 24.04 VM, 4 GB RAM)

Provider firewall: allow inbound 22, 80, 443 only.

```bash
apt update && apt install -y docker.io docker-compose-v2 nginx certbot python3-certbot-nginx git jq
git clone https://github.com/rimonhanna/linkedin-mcp-server.git /opt/linkedin-mcp
cd /opt/linkedin-mcp/deploy/server
docker compose build
```

## 2. Azure app registration

Entra admin center > App registrations > New registration:

1. Name it, choose "Accounts in this organizational directory only" (single
   tenant), platform **Web**, redirect URI
   `https://mcp.example.com/auth/callback` (your `OAUTH_BASE_URL` followed
   by `/auth/callback`).
2. Certificates & secrets > New client secret. Copy the **value**. It expires:
   note the date, and when you rotate it only `.env` changes; clients stay
   signed in because the signing key is not derived from it.
3. Expose an API > Add (Application ID URI, accept `api://<client id>`) >
   Add a scope named `access_as_user`, "Admins and users" may consent.
4. Manifest: set `"requestedAccessTokenVersion": 2` (in the newer manifest
   editor: `api.requestedAccessTokenVersion`).
5. Token configuration > Add optional claim > Access token > `upn`. The
   allowlist matches `upn`, else `preferred_username` (in every v2 token),
   both names in a domain your tenant verified. It does not trust `email`,
   which is the unverified `mail` attribute, unless the token also carries
   `xms_edov: true`; a guest's `upn` (`name_domain#EXT#@tenant`) matches no
   entry.
6. From Overview copy the Application (client) ID and Directory (tenant) ID.

## 3. Configure

Next to `docker-compose.yml`, create `.env` (`chmod 600 .env`; it is not
committed):

```bash
AZURE_CLIENT_ID=<application id>
AZURE_CLIENT_SECRET=<secret value>
AZURE_TENANT_ID=<directory id>
OAUTH_BASE_URL=https://mcp.example.com
OAUTH_ALLOWED_EMAILS=alice@example.com,bob@example.com
```

`OAUTH_PROVIDER=azure` is set in the compose file. The server refuses to
start if any of these is missing. Optional: `AZURE_REQUIRED_SCOPES` (default
`access_as_user`), `OAUTH_ALLOWED_REDIRECT_URIS`, `AUDIT_LOG_PATH`,
`OAUTH_JWT_SIGNING_KEY`.

`AZURE_TENANT_ID` must be the tenant's GUID; a domain or `common`,
`organizations`, `consumers` is refused at startup (tokens are checked against
the issuer the GUID names).

Only these redirect URIs may be registered by a client:
`http://localhost:*`, `http://127.0.0.1:*` (Claude Code) and
`https://claude.ai/api/mcp/auth_callback`,
`https://claude.com/api/mcp/auth_callback` (Claude web and Desktop).
`OAUTH_ALLOWED_REDIRECT_URIS` (comma-separated, `*` for a port or path
segment) replaces the list for other clients.

To add or remove a person, edit `OAUTH_ALLOWED_EMAILS` and
`docker compose up -d`. A removed address is refused on its next request.

## 4. Log in to LinkedIn on the server's IP

Never copy `~/.linkedin-mcp` from the laptop: a new IP with an old session
triggers a checkpoint.

```bash
docker compose run --rm -p 127.0.0.1:6080:6080 linkedin-mcp --login --login-viewer
```

From your laptop: `ssh -L 6080:127.0.0.1:6080 root@SERVER`, open the URL the
command printed (it carries the viewer token), sign in. Then:

```bash
docker compose up -d
```

## 5. nginx + TLS

Point `mcp.example.com` (an A record) at the server first.

```bash
cp nginx.conf /etc/nginx/sites-available/linkedin-mcp   # edit the domain
# certbot needs the cert paths to exist; get the cert before enabling the site:
certbot certonly --nginx -d mcp.example.com
ln -s /etc/nginx/sites-available/linkedin-mcp /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
```

Check: `curl -i https://mcp.example.com/mcp` answers 401 with a
`WWW-Authenticate` header naming
`/.well-known/oauth-protected-resource/mcp`, and
`curl https://mcp.example.com/.well-known/oauth-authorization-server`
returns JSON.

## 6. Clients

The URL is all any of them needs; each opens a Microsoft sign-in the first
time.

- Claude Code: `claude mcp add --transport http linkedin https://mcp.example.com/mcp`,
  then `/mcp` in a session to sign in.
- Claude web / Desktop: Settings > Connectors > Add custom connector, URL
  `https://mcp.example.com/mcp`.

After Microsoft, the server shows its own consent page once per client.

## Audit log

One JSON line per tool call, in the `linkedin-session` volume at
`/home/pwuser/.linkedin-mcp/audit.jsonl`: `ts` (UTC), `user` (email), `sub`,
`oid`, `tool`, `arguments` (strings cut at 500 characters), `outcome` and
`duration_ms`. `outcome` is:

- `ok`: the tool returned. That alone does not mean it did what was asked:
  a write that was capped, not sent or not confirmed returns normally, so the
  line copies the result's `result_status` (for example `not_sent`,
  `save_unverified`, `declaration_required`) and `section_errors` (section to
  error type, for example `{"leads": "limit_exceeded"}`) when it has them.
- `error`, with `error_type`: the tool failed.
- `refused`, with `error_type`: the server's own pacing, cooldown or busy
  browser refused it before LinkedIn was asked.
- `cancelled`: the client gave up, including while queued. A write may
  already have left; check LinkedIn.

Refused sign-ins are not tool calls; they appear in the container log as
`Refused a signed-in request from <email>`.

```bash
# Last 20 calls
docker compose exec linkedin-mcp tail -n 20 /home/pwuser/.linkedin-mcp/audit.jsonl | jq -c .
# Who called what today
docker compose exec linkedin-mcp cat /home/pwuser/.linkedin-mcp/audit.jsonl \
  | jq -r "select(.ts >= \"$(date -u +%F)\") | [.ts, .user, .tool, .outcome, .result_status // \"\"] | @tsv"
```

The OAuth state (client registrations, encrypted, and the signing key) is in
the same volume under `/home/pwuser/.linkedin-mcp/oauth/`, so rebuilds and
restarts keep everyone signed in. Deleting that directory signs every client
out.

## Watch the IP (no proxy yet)

Starting without a proxy on a datacenter IP. Signs it isn't holding:
a captcha/verification request in a tool result, the session ending within
days, or repeated `account_cooldown`. Then add a proxy: `PROXY_SERVER=...`
in `.env` next to the compose file, `docker compose stop`, redo step 4, `up -d`.

## Update

```bash
cd /opt/linkedin-mcp && git pull && cd deploy/server && docker compose up -d --build
```

The session lives in the `linkedin-session` volume and survives rebuilds.
If LinkedIn ends the session, repeat step 4 (`docker compose stop` first).

## Local egress (keep LinkedIn on your own network's address)

LinkedIn distrusts datacenter addresses: a session copied to the VM was
signed out within minutes, and the captcha on a VM login never loaded. The
free fix is to send only the browser's traffic out through a machine on your own
network (home or office; the address need not be static), over a
Cloudflare Tunnel running there:

1. On that tunnel (dashboard-managed), add a public hostname with
   service `socks-proxy` and `originRequest.ipRules` that deny private
   ranges (10/8, 172.16/12, 192.168/16, 100.64/10, 127/8, 169.254/16, ...)
   and allow `0.0.0.0/0` and `::/0` on ports 80 and 443 only. cloudflared
   denies every destination when no rule allows it.
2. Protect that hostname with a Cloudflare Access app whose only policy is
   `bypass` for this server's static IP, so it is not an open proxy.
3. Put the hostname in `.env` as `EGRESS_HOSTNAME=egress.example.com` and
   start with `docker-compose.local-egress.yml` (or copy it to
   `docker-compose.override.yml`): a `cloudflared access tcp` sidecar and
   `PROXY_SERVER=socks5://egress:1080` for the server.
4. Check: `curl --socks5-hostname <sidecar>:1080 https://checkip.amazonaws.com`
   prints your network's address, and a request to a LAN address fails.

Moving the VM changes its IP: update the Access policy first.
