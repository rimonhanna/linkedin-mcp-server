# LinkedIn MCP Server

LinkedIn MCP Server (`linkedin-mcp-server-suite`) is a Model Context Protocol (MCP) server that connects AI assistants to LinkedIn. Access profiles, companies, and job postings through a Docker container. It is derived from [mcp-server-linkedin](https://github.com/stickerdaniel/linkedin-mcp-server) by Daniel Sticker and has since been substantially modified and extended.

> **Disclaimer:** This is an independent, community project. It is not affiliated with, authorized by, endorsed by, or sponsored by LinkedIn Corporation or Microsoft. "LinkedIn" is a registered trademark of LinkedIn Corporation and is used here only descriptively to identify the third-party service this software interoperates with.

## Features

- **Profile Access**: Get detailed LinkedIn profile information including experience, education, volunteering, skills, projects, certifications, and more; returns the resolved `public_profile_url` when available, with matching top-card identity required for opaque member IDs
- **Own Profile**: Fetch the authenticated user's own profile to give agents self-context
- **Profile Connections**: Send connection requests or accept incoming ones, with optional notes
- **Recent Connections**: List your 1st-degree connections made since a date, newest first, with each one's `profileId` (what `invite_to_follow_page` takes) and the day connected
- **Sidebar Profiles**: Extract profile URLs from the sidebar recommendation sections on a profile page ("More profiles for you", "Explore premium profiles", "People you may know")
- **Structured Messaging**: Conversation reads add provider message IDs, UTC millisecond delivery timestamps, participant facts and bounded acquisition metadata; unknown facts stay absent and history exhaustion remains unknown. Inbox references include provider activity timestamps when available. Rendered text and references remain compatible.
- **Messaging**: List the inbox, read a conversation by username or thread ID, and search messages without changing read/unread state; compose/send a new message or reply inside an existing thread by thread ID, InMail included, both with explicit confirmation (profile-based send may open a separate DM, so replies go through the thread)
- **Company Profiles**: Extract comprehensive company data, including the LinkedIn company URN id (used by LinkedIn's people-search `currentCompany` URL facet)
- **Company Employees**: List employees at a company with optional keyword filtering
- **Company Search**: Search for companies by keywords and/or facets (industry, size, hq_location, has_jobs), with multi-page pagination and structured `companies` rows (name, industry, location, tagline, followers, url), capped per page under `references`
- **Job Details**: Retrieve job posting information, including how the posting takes applications (Easy Apply, external with the employer link, applied, closed)
- **Job Search**: Search for jobs with keywords and location filters
- **Saved Jobs**: List the authenticated user's jobs at one job-tracker stage (saved, in progress, applied, archived)
- **People Search**: Search for people by keywords (Boolean search) and/or facets (location, connection degree, current/past company, title via a quoted phrase in keywords, industry, school, name, profile language), keywords optional, with multi-page pagination and structured `people` rows (name, degree, headline, location, snippet, url), capped per page under `references`
- **Person Posts**: Get recent activity/posts from a person's profile
- **Company Posts**: Get recent posts from a company's LinkedIn feed
- **Home Feed**: Get recent posts from the authenticated user's LinkedIn home feed
- **Post Search**: Search posts/content globally by keyword (the "Posts" tab) with optional recency and content-type filters and `max_posts` (default 10)
- **Campaign Manager**: Read-only ad accounts (boost account included), campaign groups, campaigns with targeting and creatives, and performance analytics with optional demographic breakdowns, named by API entity with the UI label ("Campaign", "Ad set", "Ad") on every record
- **Campaign Manager changes**: Change an ad set's budget amount or dates, pause or resume it, add and remove targeting values, create a draft ad set in an existing campaign, add a company post to a draft or paused ad set, upload a company list as a matched audience (confirming accepts LinkedIn's Ads Agreement for the upload) and save an ad set's targeting as an audience. Each has a dry run first (`confirm_send` false), lets through only Campaign Manager's own request for the planned change, checks the result against the record and reports `retry_safe`; none launches a campaign or touches billing
- **Sales Navigator**: Read-only account and lead search (one page of 25 per call, at most 1,000 results per search, so split a larger one by region or size), account pages, and account lists read in full, whose companies can feed `create_company_list_audience`. Needs a Sales Navigator seat; leads who opted out of third-party data sharing are left out and counted
- **Sales Navigator saved searches**: Save a lead or account search under a name through Sales Navigator's own Save search, with a dry run first that reports the planned search URL
- **Sales Navigator messages**: Send a new message to a lead or reply in a Sales Navigator conversation, with a dry run first that reports the message type, its InMail cost and the credits left; spending an InMail credit needs its own `spend_inmail_credit` flag
- **Bulk Profile Enrichment**: Queue a large list of profiles and work through it in small, human-paced bunches, resumable across days under a shared account-safety budget
- **Company Enrichment**: Resolve and cache company firmographics (industry, size, HQ) and live open roles, cache-first with configurable TTLs, batching via company search, with an optional `about` pass for deeper firmographics and a `query_company_cache` tool to filter cached companies without hitting LinkedIn
- **Compact References**: Return typed per-section links alongside readable text without shipping full-page markdown

## Quick Start

The image ships full Chromium. Log in once through a browser the container shows you in your own browser tab.

macOS / Linux:

```bash
# Create the directory first so the container can save your session into it
mkdir -p ~/.linkedin-mcp
docker run -it --rm \
  -v ~/.linkedin-mcp:/home/pwuser/.linkedin-mcp \
  -p 127.0.0.1:6080:6080 \
  rimonhanna/linkedin-mcp-server:latest \
  --login --login-viewer
```

PowerShell (Windows):

```powershell
$sessionDir = Join-Path $env:USERPROFILE ".linkedin-mcp"
New-Item -ItemType Directory -Force -Path $sessionDir | Out-Null
docker run -it --rm `
  -v "${sessionDir}:/home/pwuser/.linkedin-mcp" `
  -p 127.0.0.1:6080:6080 `
  rimonhanna/linkedin-mcp-server:latest `
  --login --login-viewer
```

Open the full URL the command prints (it carries the access token) and sign in. Ctrl+V (Cmd+V on a Mac) pastes plain ASCII text, such as a password from your password manager, into the login browser. The viewer closes itself afterwards; let the command exit on its own so the session is stored completely. It gives up after 30 minutes.

Keep the same host directory mounted at `/home/pwuser/.linkedin-mcp` on every later `docker run`. A session created on the host with `uvx linkedin-mcp-server-suite --login` works too, and the container then rebuilds its own profile from those cookies on each start.

If an older rootful Docker run left that host directory owned by root, repair it with `sudo chown -R "$(id -u):$(id -g)" ~/.linkedin-mcp`.

**Configure Claude Desktop with Docker**

**macOS / Linux (absolute path in JSON):**

```json
{
  "mcpServers": {
    "linkedin": {
      "command": "docker",
      "args": [
        "run", "--rm", "-i",
        "-v", "/absolute/path/to/.linkedin-mcp:/home/pwuser/.linkedin-mcp",
        "rimonhanna/linkedin-mcp-server:latest"
      ]
    }
  }
}
```

Spell that first path out in full. A client runs `docker` directly rather than through a shell, so a leading `~` reaches Docker unexpanded and it refuses the mount.

**PowerShell (Windows):** use a forward-slash JSON path. A backslash path like
`C:\Users\Alice\.linkedin-mcp` fails JSON parsing because `\U` is an invalid
escape. Replace `Alice` with your username.

```json
{
  "mcpServers": {
    "linkedin": {
      "command": "docker",
      "args": [
        "run", "--rm", "-i",
        "-v", "C:/Users/Alice/.linkedin-mcp:/home/pwuser/.linkedin-mcp",
        "rimonhanna/linkedin-mcp-server:latest"
      ]
    }
  }
}
```

Use `$env:USERPROFILE\.linkedin-mcp` when constructing the host path outside JSON.

> **Note:** Plain `--login` does not publish a viewer. Use `--login --login-viewer` only for the one-shot login container, with port 6080 published to loopback.
>
> **Note:** `stdio` is the default transport. Add `--transport streamable-http` only when you specifically want HTTP mode.
>
> **Note:** In HTTP mode the endpoint has no authentication, so the address it
> is published on is the only thing limiting who can use your LinkedIn session.
> Publish to loopback: `-p 127.0.0.1:8080:8080` together with
> `--host 0.0.0.0`. The wildcard host is required for the server to be reachable
> inside the container at all; the `127.0.0.1:` prefix on `-p` is what keeps it
> off your network. Without that prefix Docker publishes on every interface.
> Only expose it more widely behind something that authenticates.
>
> **Note:** Only one process uses the browser at a time; others wait briefly
> and take over when it finishes a call. That coordination does not reach
> between the host and a container sharing the mounted `~/.linkedin-mcp`
> directory, so do not run `--login` or `--logout` on the host while a
> container is running.

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `USER_DATA_DIR` | `~/.linkedin-mcp/profile` | Browser profile directory. The container default always works; any other path needs one run with `--claim-profile-root` first. |
| `LOG_LEVEL` | `WARNING` | Logging level: DEBUG, INFO, WARNING, ERROR |
| `TIMEOUT` | `5000` | Browser timeout in milliseconds |
| `TOOL_TIMEOUT` | `180` | Timeout for a whole tool call, in seconds. Raise it for heavy scrapes, slow networks, or a cold-start browser. |
| `LOGIN_TIMEOUT` | `1800` | How long the login browser waits for you to finish signing in, in seconds (`0` = no limit). The Docker viewer ends the login after 30 minutes either way. |
| `LOGIN_INLINE_WAIT` | `25` | How long a tool call waits for a login to finish, in seconds (max 45). Not used in Docker, where `--login --login-viewer` is the login path. |
| `BROWSER_WAIT` | `25` | How long to wait for another server process on the same version to hand over the shared browser, in seconds (max 45; `0` = report busy at once). A holder on another version is refused at once. |
| `BROWSER_MIN_HOLD` | `20` | Shortest time a process keeps the shared browser before handing it over, in seconds. Clamped to 3 seconds below `BROWSER_WAIT`, so raise that one along with it. Higher means fewer browser restarts but longer waits for other clients. |
| `BROWSER_IDLE_TIMEOUT` | `600` | Close an idle browser and release the profile after this many seconds without a tool call (`0` = keep it open). |
| `TOOL_CALL_GAP_SECONDS` | `8` | Read minimum of the random gap between two tool calls, in seconds; the default band is 8–20 s for reads and 20–60 s for `connect_with_person` / `send_message` / `reply_to_conversation` / the Sales Navigator send tools / `withdraw_invitations` / `invite_to_follow_page` and the Campaign Manager writes, and every bound scales with this value (`0` = no spacing). LinkedIn answers bursts of navigations with HTTP 429 and checkpoints. Tools answered from local disk never wait. |
| `HOURLY_ACTIONS_MAX` | `40` | LinkedIn-touching actions allowed in any rolling hour across every session sharing the ledger; a call over it is refused with an `account_cooldown` error naming `resume_at`; the bulk enrichment tools plan their bunch against the headroom instead. |
| `ACCOUNT_COOLDOWN_DISABLED` | unset | `1` stops a throttle signal (HTTP 429, rate-limit page) from pausing the account. By default one signal pauses every session for 30 min, escalating to 2 h, 4 h and 8 h for further signals within a day; delete `until` from `jobs/__account_cooldown__.json` to release it by hand. |
| `NAV_DELAY_SECONDS` | `2` | Pause between page navigations inside one tool call, in seconds. |
| `AUTH_PROBE_CACHE_SECONDS` | `1800` | How long a passed `/feed/` session check is reused across server starts with the same cookies, in seconds (`0` = check on every start). |
| `DAILY_ACTIONS_MAX` | `150` | Ceiling on any enrichment job's `daily_cap`; may be raised or lowered. Raising it raises detection exposure in step. |
| `PROFILE_LOADS_MAX` | `150` | Profile page loads per rolling 24 h; may be raised or lowered. The budget is charged per page load, and a call that would break a cap is refused with `limit_exceeded` and the time to resume. |
| `SEARCH_PAGES_MAX` | `100` | Search result pages per rolling 24 h, Sales Navigator search pages included; may be raised or lowered. |
| `INVITES_MAX` / `INVITES_WEEKLY_MAX` | `20` / `160` | Invitations per rolling 24 h / per calendar week (resets Monday 00:00 local time). Both may be raised or lowered. |
| `MESSAGES_MAX` | `50` | Messages per rolling 24 h; may be raised or lowered. |
| `SALES_NAVIGATOR_MESSAGES_MAX` | `50` | Sales Navigator messages and replies per rolling 24 h, counted apart from `MESSAGES_MAX` (a dry run is never counted); may be raised or lowered. |
| `CAMPAIGN_WRITES_MAX` | `30` | Campaign Manager writes per rolling 24 h that left the browser (a dry run is never counted); may be raised or lowered. |
| `PAGE_INVITES_MAX` | `20` | Invitations to follow a company page per rolling 24 h that left the browser (a dry run is never counted); may be raised or lowered. |
| `SALES_LIST_WRITES_MAX` | `30` | Sales Navigator account-list requests (create, add, delete) and saved searches per rolling 24 h that left the browser (a dry run is never counted); may be raised or lowered. |
| `WORKING_HOURS_DISABLED` | off | The account budget is on business hours by default (09:00-18:00, lunch and weekends off): invitations, messages and Campaign Manager writes wait for the window, and profile/search loads run on half their cap outside it. `1` turns both off. The hours follow the container's clock, which is UTC unless `TZ` is set (`-e TZ=Europe/Berlin`). |
| `DAILY_ACTIONS_DEFAULT` | `100` | `daily_cap` when a job does not set one. |
| `DAILY_CAP_JITTER` | `0.15` | Fraction shaved off the daily cap at random each day. |
| `WARMUP_CAPS` | `10,20,50` | Per-day caps during the warm-up ramp, one per step. |
| `WARMUP_DAYS` | `7,14,21` | Day thresholds for each warm-up step. |
| `STEP_DELAY_MIN_SECONDS` / `STEP_DELAY_MAX_SECONDS` | `8` / `25` | Gap between page loads inside an enrichment bunch, in seconds. |
| `BUNCH_PAUSE_MIN_SECONDS` / `BUNCH_PAUSE_MAX_SECONDS` | `60` / `3600` | Clamp on the pause between enrichment bunches, in seconds. |
| `BUNCH_PAUSE_JITTER` | `0.25` | ± fraction on the bunch pause. |
| `BUNCH_SIZE_MAX` | `25` | Ceiling on `bunch_size` per enrichment call. |
| `BUNCH_SEARCHES_MAX` | `20` | Ceiling on `bunch_searches` per company-enrichment call. |
| `RATE_LIMIT_RETRY_DELAY_SECONDS` | `5` | Base delay before retrying a soft 429, in seconds. |
| `RATE_LIMIT_RETRY_BUDGET` | `2` | Soft-429 retries per navigation. |
| `RATE_LIMIT_BACKOFF_DELAY_SECONDS` | `5` | Base of the hard-429 backoff, in seconds. |
| `RATE_LIMIT_BACKOFF_MAX_SECONDS` | `30` | Cap on one backoff wait, in seconds. |
| `RATE_LIMIT_BACKOFF_MAX_DOUBLINGS` | `8` | Doublings before the backoff stops growing. |
| `RETRY_AFTER_CEILING_SECONDS` | `3600` | Cap on a relayed `Retry-After`, in seconds. |
| `LOGIN_INLINE_WAIT_MAX` | `45` | Ceiling on `LOGIN_INLINE_WAIT`. |
| `BROWSER_WAIT_MAX` | `45` | Ceiling on `BROWSER_WAIT`. |
| `BLOCK_SUBRESOURCES` | on | Abort images, fonts and media instead of fetching them. A LinkedIn page pulls 100+ subrequests and text extraction reads none of these three, so this is the largest single lever against HTTP 429. Stylesheets are always fetched: layout decides `innerText` and visibility. |
| `AUTO_IMPORT_FROM_BROWSER` | on | Import a session from a signed-in local browser on the first tool call that needs one. Skipped in containers, which have no host browser or keychain. |
| `TRANSPORT` | `stdio` | Transport mode: stdio, streamable-http |
| `HOST` | `127.0.0.1` | HTTP server host (for streamable-http transport) |
| `PORT` | `8000` | HTTP server port (for streamable-http transport) |
| `HTTP_PATH` | `/mcp` | HTTP server path (for streamable-http transport) |
| `OAUTH_PROVIDER` | - | `azure` turns on Microsoft sign-in for streamable-http. The server then refuses to start unless `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET`, `AZURE_TENANT_ID`, `OAUTH_BASE_URL` and `OAUTH_ALLOWED_EMAILS` are all set. Refused on stdio. Setup: [`deploy/server/README.md`](https://github.com/rimonhanna/linkedin-mcp-server/blob/main/deploy/server/README.md). |
| `AZURE_CLIENT_ID` / `AZURE_CLIENT_SECRET` | - | The Entra app registration's client id and secret. |
| `AZURE_TENANT_ID` | - | Your tenant's GUID (Directory (tenant) ID). A domain or `common` / `organizations` / `consumers` is refused at startup. |
| `AZURE_REQUIRED_SCOPES` | `access_as_user` | Scope names under the app registration's "Expose an API", space- or comma-separated, unprefixed. |
| `OAUTH_BASE_URL` | - | The public URL clients reach, `https` unless it is loopback. Register `<OAUTH_BASE_URL>/auth/callback` as the app's redirect URI. |
| `OAUTH_ALLOWED_EMAILS` | - | Comma-separated addresses that may sign in, case-insensitive, matched on every request against the token's `upn`, else `preferred_username`. The unverified `email` claim counts only with `xms_edov: true`. |
| `OAUTH_ALLOWED_REDIRECT_URIS` | `http://localhost:*`, `http://127.0.0.1:*`, `https://claude.ai/api/mcp/auth_callback`, `https://claude.com/api/mcp/auth_callback` | Redirect URIs an OAuth client may register, comma-separated; replaces the default list. |
| `OAUTH_JWT_SIGNING_KEY` | generated | Signs the tokens this server issues. Unset, a key is generated once into `~/.linkedin-mcp/oauth/`, next to the encrypted client registrations, so mount that directory to keep clients signed in across restarts. |
| `AUDIT_LOG_PATH` | `~/.linkedin-mcp/audit.jsonl` with sign-in, else off | Append one JSON line per tool call: `ts`, `user`, `sub`/`oid`, `tool`, `arguments` (strings cut at 500 characters), `outcome` (`ok`, `error` with `error_type`, `refused`, `cancelled`), the result's `result_status` and `section_errors` types when it reports them (a capped or unsent write still returns `ok`), and `duration_ms`. |
| `SLOW_MO` | `0` | Delay between browser actions in ms (debugging) |
| `HEADLESS` | `false` | Docker runs full headed Chromium on a virtual display. Set `true` only for Chromium's real headless mode, which identifies itself as `HeadlessChrome`. |
| `DAEMON_ENABLED` | `false` | The experimental shared-browser daemon is ignored in Docker. |
| `VIEWPORT` | `1280x720` | Viewport size as WIDTHxHEIGHT. Only applies with `HEADLESS=true`; a headed Docker run uses its real window size. |
| `CHROME_PATH` | - | Path to Chrome/Chromium executable (rarely needed in Docker) |
| `PROXY_SERVER` | - | Route browser traffic through a proxy, as `scheme://host:port` (`http`, `https`, `socks4`, `socks5`), or with credentials as `http://user:pass@host:port`. Only the browser is routed, not the MCP transport. Inside a container `127.0.0.1` is the container itself, so a relay on the host is `host.docker.internal` (native Linux Docker also needs `--add-host=host.docker.internal:host-gateway`). A container on your own machine leaves through your address and needs no proxy. One on a cloud host or in another country does: take a dedicated static ISP address, or a sticky session from a residential pool, and create the session through it with `--login --login-viewer`. Details under [Using a proxy](https://github.com/rimonhanna/linkedin-mcp-server#using-a-proxy). |
| `PROXY_USERNAME` | - | Username for the proxy |
| `PROXY_PASSWORD` | - | Password for the proxy. Env-only, since command-line arguments are readable by every user on the machine. Chromium cannot authenticate to a SOCKS proxy, so credentials need an `http(s)` endpoint. |
| `PROXY_BYPASS` | - | Comma-separated hosts to reach directly instead of through the proxy |
| `LINKEDIN_EXPERIMENTAL_PERSIST_DERIVED_SESSION` | `false` | Experimental: keep the container's derived profile across restarts instead of rebuilding it on each start |
| `LINKEDIN_TRACE_MODE` | `on_error` | Trace retention: `on_error` keeps artifacts only from failed runs, `always` keeps every run, `off` keeps none |

**Example with custom timeouts (macOS / Linux):**

```json
{
  "mcpServers": {
    "linkedin": {
      "command": "docker",
      "args": [
        "run", "-i", "--rm",
        "-v", "/absolute/path/to/.linkedin-mcp:/home/pwuser/.linkedin-mcp",
        "-e", "TIMEOUT=10000",
        "-e", "TOOL_TIMEOUT=300",
        "rimonhanna/linkedin-mcp-server"
      ]
    }
  }
}
```

**Example with custom timeouts (Windows):**

```json
{
  "mcpServers": {
    "linkedin": {
      "command": "docker",
      "args": [
        "run", "-i", "--rm",
        "-v", "C:/Users/Alice/.linkedin-mcp:/home/pwuser/.linkedin-mcp",
        "-e", "TIMEOUT=10000",
        "-e", "TOOL_TIMEOUT=300",
        "rimonhanna/linkedin-mcp-server"
      ]
    }
  }
}
```

## Repository

- **Source**: <https://github.com/rimonhanna/linkedin-mcp-server>
- **License**: Apache 2.0
