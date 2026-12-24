# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

- Before changing repository knowledge, invariant comments, or temporary migration artifacts, read the [knowledge policy](docs/knowledge-policy.md).

## Development Commands

- Use `uv` for dependency management: `uv sync` (dev: `uv sync --group dev`)
- Lint: `uv run ruff check .` (auto-fix with `--fix`)
- Format: `uv run ruff format .`
- Type check: `uv run ty check` (using ty, not mypy)
- Tests: `uv run pytest` (with coverage: `uv run pytest --cov`)
- Pre-commit: `uv run pre-commit install` then `uv run pre-commit run --all-files`
- Run server locally: `uv run -m linkedin_mcp_server --no-headless`
- Run via uvx (PyPI/package verification only): `uvx linkedin-mcp-server-suite`
- Docker build: `docker build -t linkedin-mcp-server .`
- Install browser: `uv run patchright install chromium`

## Scraping Rules

- **One section = one navigation.** Each entry in `PERSON_SECTIONS` / `COMPANY_SECTIONS` (`scraping/fields.py`) maps to exactly one page navigation. Never combine multiple URLs behind a single section.
- **Minimize DOM dependence.** Prefer innerText and URL navigation over DOM selectors. When DOM access is unavoidable, use minimal generic selectors (`a[href*="/jobs/view/"]`) — never class names tied to LinkedIn's layout.
- **Detection must be locale-independent.** Classification logic — connection state, action availability, button identity — must rely on URL patterns (`/in/USER/edit/intro/`, `/edit/forms/recommendation/`, `/messaging/compose/`), untranslated design-system tokens (the `_connect` / `_pending` suffix of a `ConnectButtonstate:` `componentkey`), attribute *presence* (`aria-label` exists, `aria-expanded` exists, `aria-disabled` exists), or structural counts — never on text values like "Connect", "Follow", "Message", "1st", "Pending". The verb in an `aria-label` is locale-dependent; whether the attribute exists is not. Where text is genuinely the only signal, guard it behind an explicit per-locale table and document the limitation in code.
- **A write goes through the app's own control when it has one.** The app sends its own request (driven through the UI), a page-scoped guard window admits it only when it is exactly the planned one, and a read-back confirms it where the target can be read (the Campaign Manager writes, the Sales Navigator create-list form). A request the tool composes itself is the documented exception, kept only where no locale-free control sends the planned request: today `add_accounts_to_sales_navigator_list` and `delete_sales_navigator_account_list`, which send a request shaped like the app's own through `sales_navigator_list_guard`'s one-request window. The delete is confirmed by the list's page then refusing that id; the add has no read-back, and Sales Navigator's own per-account answer is its confirmation (the list's `entityCount` cannot say which accounts went in). Why, and when to revisit: `docs/decisions/2026-11-24-sales-navigator-list-writes.md`.

## Browser Identity Rules

- **The browser must not contradict itself.** Anything it says about itself has
  to survive being checked against another surface of the same browser: the
  user-agent against `sec-ch-ua`, the page against its workers and iframes, the
  reported screen against the window sitting on it. The goal is coherence, not
  invisibility — invisibility cannot be proven, while a contradiction is a fact
  and can be found by anyone who looks twice.
- **Never inject a fingerprint.** No `user_agent`, no custom headers, no
  spoofed client hints. Patchright's own guidance says the same, and every
  override measured here made things worse: a `user_agent=` argument changes
  the string but not the client hints, and never reaches service workers at
  all ([playwright#5237](https://github.com/microsoft/playwright/issues/5237),
  closed as an upstream Chromium bug). A browser telling the truth beats one
  caught lying.
- **A proxy must contain every egress path, not just HTTP.** WebRTC uses UDP
  and went around a configured proxy until the switches in
  `browser_launch.py`. DNS and QUIC belong to the same family; check them
  before assuming a new setting is contained.
- **Verify identity changes by measurement.** `docs/browser-fingerprint.md`
  lists the four detectors, what each one alone would miss, and the values
  measured so far. A launch-configuration change without a measurement against
  them is a guess.

## Profile Safety Rules

- **Nothing is moved or deleted under a root the server cannot prove it owns.**
  Every operation that calls `rmtree`, `shutil.move`, `unlink` or `rename` on a
  user-supplied path goes through `_owned()` in `session_state.py`, which
  answers from `profile_claim.require_profile_claim`. Adding a destructive
  operation without routing it through that is the one change this rule exists
  to catch: `USER_DATA_DIR` accepts any path, and a mistyped one costs a
  directory nobody meant to name.
- **Guard the configured source root, once, before any short-circuit.** Not the
  derived paths, which are computed from a root that already passed, and not
  after an exists-or-empty check, which a foreign directory reaches without ever
  being judged. A check on a derived runtime profile is worse than none: it
  asks about a nested auth root the server deletes on purpose, while reading as
  protection.
- **The auth root is the blast radius, not the profile.** `cookies.json`,
  `source-state.json`, `profile.lock`, `profile.handoff`, `profile.holder`,
  `runtime-profiles/` and every `invalid-state-*` live one level *above*
  `USER_DATA_DIR`, so the emptiness of the profile says nothing about what a
  rotation takes with it. `auth-probe.json` sits there too, holding the time of
  the last passed `/feed/` probe and a hash of the cookies it saw; it is not a
  session artifact, so a rotation leaves it behind and the next login's new
  `li_at` stops matching it.
- **Expand and resolve together, always.** Doing one without the other lets a
  symlink move the profile out of one directory while its sidecars come from
  another. Use `session_state.canonical()`.
- **A browser older than the profile is refused, and only that direction.**
  `browser_downgrade.refuse_a_downgrade()` runs in `BrowserManager.start()`
  before anything is created or opened. Chromium does not stop a downgrade on
  macOS or Linux: it opens the profile and lets each store decide for itself,
  and a store that answers `INIT_TOO_NEW` is dropped in silence. Losing the
  cookie store that way looks exactly like an expired session. Every unknown
  here fails open (an unreadable marker, a binary that will not name itself),
  because not knowing is not evidence. That trade is one-shot per profile: the
  older browser then rewrites `Last Version` down to its own number, so the
  evidence is gone for good, which is why those two branches warn.
- **Never ask a Windows browser for its version.** Chromium compiles
  `HandleVersionSwitches` only under `BUILDFLAG(IS_POSIX)`, so there `--version`
  is an unrecognised switch and the binary starts a browser on whatever profile
  it defaults to. The guard is off on Windows on purpose; a version could only
  come from the executable's file-version resource.
- **Two versions only compare inside one product.** `Last Version` records a
  number and no product, so a comparison across products compares two
  numbering schemes: Vivaldi is on 7.x and Edge's build number sits an order
  of magnitude below Chrome's under the same major. Only the Chrome-family
  names in `_COMPARABLE_PRODUCTS` are compared, matched **whole and never as a
  prefix** — a prefix scan accepted a launcher script announcing itself as
  `Chromium launcher 1.2.3` and refused the newer browser behind it. And only
  for the *running* binary, which is all `--version` can identify. A profile
  written by a fork is therefore still refused; that one is not repairable from
  `Last Version`, and the error says so by naming the number to go back to
  rather than a browser.
- **Never trim `_COMPARABLE_PRODUCTS` to one name.** At the current lock two
  are live at once, on the same release: Playwright downloads its own Chromium
  build for Linux arm64 and Chrome for Testing everywhere else, so the
  published arm64 container reports `Chromium` while the amd64 one and macOS
  report `Google Chrome for Testing`, at the same revision. Dropping either
  entry turns the guard off for a shipped platform. That is the split *at the
  lock* and it does not hold across the whole supported range: at the declared
  floor every platform reports `Chromium`, and revision 1200 moved macOS and
  Linux x64 together, leaving only Linux arm64 behind. Which is the point:
  both managed names occur, and which one where depends on when and where, so
  neither is redundant. The third entry, `google chrome`, is not a managed
  browser at all but what an operator's own binary reports under `CHROME_PATH`,
  and it earns its place only when *that* Chrome is the older one: the guard
  reads the running binary, never the profile's writer. `browsers.json` is not
  evidence here: its `title` key dates from patchright 1.58.0 and omits the
  `Google` the binary prints. See `_COMPARABLE_PRODUCTS` for the measurements.

## Extension Bundle Rules

- **An optional `user_config` field needs a `default`.** A host substitutes
  `${user_config.NAME}` from the manifest's defaults plus the answers the user
  gave; a field in neither is not in that map, so the placeholder is handed to
  the server verbatim as if it were a setting. Measured in Claude Desktop's own
  substitution routine. `required: true` is the other safe shape, because a
  host skips the whole MCP config while a required field is empty.
  `tests/test_manifest.py` holds this line; `mcpb validate` does not, and
  cannot: the schema knows nothing about substitution.
- **What counts as a sufficient default depends on where the placeholder
  sits.** In a string, which is where the four `env` mappings sit, `""` is
  enough: it substitutes to nothing and the loader reads an empty variable as
  unset. As an entire element of `args` it is not, because that substitution
  is guarded by a truthiness test on the replacement and `""` is falsy, so the
  element keeps its literal. An array-valued default reached from a string is
  refused outright and also keeps the literal. Measured; the test knows all
  three.
- **A placeholder that does reach the process is not a value.** `_env()` in
  `config/loaders.py` drops it. Both directions matter and only one is loud:
  `PROXY_SERVER` fails validation and stops the server, while
  `PROXY_USERNAME` is offered to the proxy as a credential and comes back as a
  timeout that reads like an expired session.

## Tool Return Format

All scraping tools return: `{url, sections: {name: raw_text}}`.

Optional additional keys:

- `references: {section_name: [{kind, url, text?, context?, value?}]}` — LinkedIn URLs are relative paths; `value` carries non-URL identifiers (e.g. company URN id for `kind: "company_urn"`)
- `section_errors: {section_name: {error_type, error_message, issue_template_path, runtime, ...}}` — expected page states carry only `error_type` and `error_message`, because there is no defect to file: `contact_info` reports `OverlayRootNotFoundError` when neither `dialog[open]` nor `.artdeco-modal__content` was on the page, and the profile text underneath is never substituted for contact details; `get_job_details` reports `description_missing` when the captured text carries no description heading, and keeps the text it did read
- `unknown_sections: [name, ...]`
- `job_ids: [id, ...]` (search_jobs and get_saved_jobs)
- `people: [{name, degree, headline, location, snippet, url[, followers]}]` (search_people) and `companies: [{name, industry, location, tagline, followers, url}]` (search_companies) — rows parsed from each page's text by `scraping/search_parse.py` before the pages are joined, deduped by `url` across pages; `url` may be null when a card could not be paired with an anchor. A parser failure logs a warning and yields an empty list; the raw text is still returned.
- `result_count: int | null` (search_people and search_companies) — the first page's "About N results" header. Present on company search; null on the measured people-search page shape, which renders no such header.
- `total: {count, exact}` (search_jobs only) — the result count LinkedIn advertises on the first page; `exact` is false for a lower bound such as "500+"
- `promoted_job_ids: [id, ...]` (search_jobs only) — the subset of `job_ids` shown as promoted; present only when every page could be read, so an empty list means none were
- `pagination: {pages_fetched, next_offset, reason}` (search_jobs only) — why paging stopped: `complete`, `max_pages`, `time_budget` or `no_new_ids`; `next_offset` is the `start` the next page would have used. Absent when a failure stopped the search, which `section_errors` then explains; a `filters_dropped`, `no_matching_jobs` or `ai_search_unverified` entry is not a failure and keeps it
- `pagination: {pages_fetched, reason}` (search_people) — why paging stopped: `complete`, `max_pages` or `time_budget`, the last when the next page, costed as the navigation delay plus the slowest page so far, would end past `tool_timeout_seconds` x `DEADLINE_FRACTION` from arrival; the pages read are kept. Absent when a failure stopped the walk, which `section_errors` then explains, or when a page came back empty without an error, which files no `section_errors` entry
- `applied_location: str` (search_jobs only) — the place the classic page's heading ("<keywords> in <place>") says the search applied, read from the first page's text behind the asked keywords; absent when no `location` was given or the heading is in another shape. The joiner is en-US only (`JobSearchTextTable`), so another locale omits it
- `section_errors.location.error_type: "location_unresolved"` (search_jobs only) — LinkedIn's own location dropdown (`FacetResolver.resolve_geo_urn`, the same one people and company search use) did not resolve `location` to a geo id (or the search budget left too little time to try), so it was sent as free text, which the classic page places by its own lights ("Amsterdam" landed in Mpumalanga, South Africa). The results are kept. A resolved place is sent as `geoId` instead and cached for the process, so only a new place name costs the dropdown's navigation
- `section_errors.search_results.error_type: "ai_search_unverified"` (search_jobs only) — LinkedIn served its AI search at `/jobs/search-results` (host and path checked) instead of the classic page the URL asks for with `skipRedirect=true`. That page does not reliably apply a free-text location and renders a full page of postings under "99+ results" even for a nonsense query, with no signal that tells matches from filler, so `job_ids` and the text are kept but may not match the search. It replaces a `filters_dropped` entry for the same results and names the dropped filters itself; it leads over an expected stop such as a rate limit, whose message then follows it and `pagination` is absent
- `apply: {type, url?}` (get_job_details) — how the posting takes applications, read from the page the posting capture already loaded, with no extra navigation and no click: `type` is `applied` or `closed` (from the captured text above the description heading), else `easy_apply` (an anchor into the posting's own `/apply/` route, or a button whose whole text is the en-US label), `external` (an Apply link into `/safety/go` above the description heading) or `unknown`. `url` is the employer's application link, present for external postings only and never fetched; one naming a loopback, private or LinkedIn-only address is withheld, and `section_errors.apply` then reports `apply_link_missing`. The words it reads are en-US only, so another locale answers `unknown` or misses a state
- `ad_accounts`, `campaign_groups`, `campaigns`, `campaign`, `creatives`, `analytics` (the Campaign Manager tools in `tools/campaign_manager.py`): top-level keys are snake_case and inner fields camelCase, like `StructuredConversation`. Names follow the API, not the UI (API campaign group = UI "Campaign", campaign = "Ad set", creative = "Ad"), and every entity carries `kind` (`ad_account|campaign_group|campaign|creative`) and `uiLabel`. Money is `{amount, currencyCode}` with `amount` a decimal string; analytics metrics stay the numbers LinkedIn returned. `get_campaign` returns its group as `campaign_groups: [group]` and `list_campaigns` the account as `ad_accounts: [account]`; a boost account carries `boost: true`. `analytics.window.source` is `page` (the period Campaign Manager showed) or `requested`. Partial reads use `section_errors`, keyed by section (`ad_accounts`, `boost_accounts`, `campaign_groups`, `campaigns`, `creatives`, `analytics`, `demographics_<pivot>`), each with an `error_type` of `page_limit`, `unavailable` or `account_setup_redirect`. For `get_campaign_analytics`, `page_limit` on `analytics` or `demographics_<pivot>` means Campaign Manager's table asked for only some entities (it follows its status filter): the rows cover those, the message counts the rest, and top-level `uncovered` lists them as `{kind, id, name, status}`; a draft never ran, so it is never counted as left out, and partial demographics are not the account's totals
- `campaign_action_result` (the Campaign Manager writes in `tools/campaign_manager_actions.py`, built by `scraping/campaign_manager_results.py`): `{url, status, message, retry_safe}` plus, when known, `target: {kind, uiLabel, id, accountId, name, status}`, `planned` (the full change, also on a dry run), `applied` (what the re-read record confirmed), `created_id` and `refused: [{method, resource, reason}]` (the app's requests the write window aborted). Top-level keys snake_case, inner camelCase, like the reads. `status` is from the tool's closed `STATUSES` set; `message` is our own sentence, never LinkedIn's localized text. `retry_safe` is true exactly when none of the app's writes left the browser; `invalid_change` is decided before the browser starts. A success status (`SUCCEEDED`) needs LinkedIn's 2xx and a matching re-read; a 2xx with a mismatching or unreadable re-read is `save_unverified`. `political_ad` (`update_campaign`, `update_campaign_targeting`, `create_campaign_draft`) is the user's own legal declaration whether an EU-targeted ad set's ads are political, never defaulted by the tool: without it the app's question is closed and the result is `declaration_required` (retry_safe), with it exactly that answer is given and only the matching `politicalIntent` is admitted; the app's own writes of `politicalIntent` are decided by `refuse_intent`: its reset to `NOT_DECLARED` on targeting without an EU location passes only when no declaration is erased (else `declaration_would_clear`; with `political_ad`, `declaration_cleared_by_linkedin`), and the newer editor's silent `NOT_POLITICAL` only with `political_ad` false (`declaration_required` without, `declaration_not_offered` with true); a dry run's `planned.politicalAdQuestion` is `will` or `may`
- `accounts`, `leads`, `account`, `account_lists`, `account_list`, `lead_lists`, `lead_list`, `paging`, `withheld` (the Sales Navigator tools in `tools/sales_navigator.py`, read by `scraping/sales_navigator.py` from the page's own `/sales-api/` responses): top-level keys snake_case, inner fields camelCase, like the Campaign Manager reads. `accounts` holds search cards (`search_sales_navigator_accounts`) or a list's rows (`get_sales_navigator_account_list`); a lead's `id` is the profile id from its `fs_salesProfile` URN (the URN itself is not returned: its last part is a per-viewer token) and `profileUrl` `/in/<id>` is a link only, not a public identifier. `connect_with_person` takes an `ACw`/`ACo` id, `/in/<id>` URL, lead URN or URL, or `urn:li:fsd_profile` URN (`scraping/connect_target.py`, read like `invite_to_follow_page`'s invitees) and resolves it to the public identifier its invite check matches by opening `/in/<id>/` (LinkedIn redirects to `/in/<vanity>/`, measured 2026-11-27); it acts only when the landed page and the page it invites from both carry a profile URN that is the member asked for, else `identity_unconfirmed` with nothing sent, and refuses a `urn:li:member` URN before any page load (no measured route opens a profile by member number). `send_message` accepts an id too (it takes the recipient from the landed profile page and its Message action, never from the value passed). Lead search filters are checked against the request the page sent, so a filter the page drops or rewrites is an error; that proves neither that the server applied it nor that an id is right (an unknown list id may return 0 rows). An exclusion (`exclude_industry`, lead search's `exclude_current_company` and `exclude_lead_list`) is a value with `selectionType:EXCLUDED` on the same filter as the include, and is checked the same way; a value passed both as include and exclude is refused before the search. When no row matches every filter, Sales Navigator drops one and answers near matches, naming it in `metadata.appliedRelaxation.droppedFilters`; when it names any filter (the echo check already proved the request carried exactly the asked ones), account search, lead search and `get_sales_navigator_lead_list` (on any page) return no rows, `paging.total` 0 and `section_errors.accounts` / `section_errors.leads` with `error_type: "filters_relaxed"` naming the parameter. `get_sales_navigator_lead_list` reads at most 20 search pages per call; a pacing cap refusing a later page keeps the rows read and files `section_errors.leads` with `error_type: "limit_exceeded"`, the cap, `resume_at` and `next_page`. `lead_lists` and `get_sales_navigator_lead_list`'s `leads` (a lead search filtered to the list, so search paging with `next_page`) follow the account-list reads. Display-text fields (`industry`, `employeeCountRange`, seniority `name`) are in the member's UI language; ids carry identity. Searches add `paging: {page, start, count, total, resultCap, capped, more}` (`resultCap` is 1,000: `capped` means split the search). Lead search adds `withheld: {count, reason}`, only when a lead who blocked third-party data sharing was left out; such a lead is never returned or logged. Lists are read in full, one page load per 25 rows; `section_errors.account_lists` / `section_errors.accounts` with `error_type: "page_limit"` means a page did not load, the total moved while reading, or the call reached 1,000 rows or its time limit (then `next_page` is set; the time limit is `tool_timeout_seconds` x `DEADLINE_FRACTION` from arrival, checked against the slowest page so far before each page), and `section_errors.headcount` (`unavailable`, get_sales_navigator_account) means the headcount data did not arrive. The Sales Navigator send tools (`tools/sales_navigator_inbox_actions.py`, `scraping/sales_navigator_sender.py`) return the `send_message` / `reply_to_conversation` fields plus `delivery: {kind, creditCost, creditsRemaining}` (`kind` is `message`, `inmail`, `open_profile` or `teamlink`; `creditCost` is null when the page does not show whether the send uses a credit, never 0 by assumption) and, for a new message, `recipient: {leadId, name?, degree?}`
- `conversations`, `conversation`, `paging`, `marked_read` (the Sales Navigator inbox reads in `tools/sales_navigator_inbox.py`, read by `scraping/sales_navigator_inbox.py`): snake_case top level, camelCase inside, like the other Sales Navigator reads. A conversation row is `{id, participants: [{leadId, memberId, memberUrn?, name?, degree?}], unread, unreadCount, archived, inmail, messageCount?, lastMessageAt?, lastMessagePreview?, subject?}`; `id` is the thread id and `leadId` the id lead search returns. `memberId` is the numeric member id, from `memberUrn` (`urn:li:member:<n>`) or else decoded offline from `leadId`; null when neither gives one. The signed-in member is left out of `participants` by id, never by name: the member the app's `salesApiNavChrome` names (when the page loaded it), the `degree` 0 participant and the one participant present in every thread must agree, or the read is refused. `viewer_of` returns which check failed: when the chrome names a member who is no participant of the response, the refusal says "the Sales Navigator page named no participant as you", apart from a real conflict between signals ("does not agree on which participant is you"); each logs its own warning. A page whose chrome names no recognised member is told apart by the other two checks, with one warning per page load and `chrome_unavailable` set on the capture. `conversation` adds `messages` oldest first (`{id, type, fromViewer, inmail, body, senderLeadId?, senderName?, sentAt?, subject?}`) and `history: {batches, complete}`. `paging: {count, more, reason}` with `reason` one of `complete`, `limit`, `time_budget`, `no_new_rows`, `not_scrollable`, `max_scrolls`; the last four also set `section_errors.inbox` / `section_errors.search_results` (`page_limit`). `marked_read` is true only when LinkedIn answered a mark-read for the conversation during the call, which the read-state guard normally prevents; `get_sales_navigator_conversation` also returns `scan_marked_read`, true only when, for a `lead_id` read, LinkedIn answered a mark-read during the inbox scan (for whichever conversation the inbox opened)
- `conversations` (get_inbox and search_conversations, built by `messaging_payload.build_inbox_rows` from the same passive `messengerConversations` responses as the text and references, one row per conversation reference, in their order): `{id, participants: [{name, profileId, memberId}], lastActivityAt, read, preview, participantsUnconfirmed?}`. `id` is the thread id; `profileId` is the participant's `ACoA…` id from its `urn:li:fsd_profile:` identity or its `/in/<ACoA id>/` profile URL (null when absent, a vanity URL, or the two disagree) and `memberId` the number it decodes to offline (`page_invite_payload.member_id_of`), else null. The signed-in member is left out by id, never by name: the `mailboxUrn` the page sends with its conversations requests, and nothing else (no fallback, so the signed-in user is never returned as a participant). A member participant with no id is dropped rather than returned, since it may be the viewer under any name, and its row carries `participantsUnconfirmed: true`; so does a row in which no participant is the viewer by id. When the mailbox is missing or names more than one profile, `conversations` is absent and `section_errors.conversations` has `error_type: "viewer_unconfirmed"`; `sections` and `references` are unchanged either way
- `conversations` (get_unified_inbox in `tools/unified_inbox.py`, merged by `scraping/unified_inbox.py`): get_inbox then get_sales_navigator_inbox (view `all`), one page load each, up to `limit` (1-100) from each. One row per person, newest first by parsed instant (undated last): `{sources, threads: [{source: "linkedin"|"sales_navigator", id, lastActivityAt, unread, preview}], participants: [{name, memberId, profileId?, leadId?}], lastActivityAt, unread, preview, participantsUnconfirmed?}`. Threads join only when each is one-to-one, confirmed and carries an equal `memberId`, never on a name; a group thread, an unconfirmed row and a null `memberId` stay on their own. `unread` is true when any thread is, null when none is but one is unknown. A thread past `limit` in its inbox is not seen, so a row can miss one. A source that raised is `section_errors.linkedin` / `section_errors.sales_navigator` (`{error_type, error_message}`, or the pacing fields of `limit_exceeded_section_error`) and the other source is still returned; a rate limit, an `AccountRestrictedError`, an account cooldown raised by the LinkedIn read, or an account cooldown that began during it skips the Sales Navigator read (filed as its error). An account cooldown is `{error_type: "account_cooldown", error_message, resume_at}`; one raised by the Sales Navigator read keeps the LinkedIn rows already read and is not retried. A source's own section errors are carried as `section_errors["<source>.<section>"]`
- `conversation` (get_unified_conversation, same modules): `{memberId, name, threads: [{source, id, history, markedRead?}], messages: [{source, id, sentAt, fromViewer, senderName, body, subject?, inmail?}]}`, messages oldest first across the threads the caller named (up to 5 per source, read one after the other; the same stops as get_unified_inbox, or the time limit costed on the slowest thread so far, skip the rest). A thread is merged only when its participants prove by id that it is one-to-one with `member_id`, else it is left out with `section_errors["<source>.<id>"]` `participant_unconfirmed`. `fromViewer` is null when a message names no sender by id. `body` falls back to the text LinkedIn shows for a message without one (a shared post). A message in both inboxes is recognised by equal text in the same second, across sources only, and kept once. `history` is each source's own bounds
- `list_write_result` (the Sales Navigator account-list writes in `tools/sales_navigator_lists.py`, built by `scraping/sales_navigator_list_writes.py`): `{url, tool, status, message, dry_run, retry_safe}` plus, when known, `list: {id, name, description, listType, listSource, entityCount, role, lastModifiedAt}` (as Sales Navigator showed it, or the planned name and description before it answered), `accounts: [{input, id, status, detail?}]` (one row per account the caller passed, in order, `input` as given; `status` is `would_add`, `duplicate`, `added`, `already_in_list`, `refused` with Sales Navigator's reason as `detail`, `unconfirmed` or `not_sent`; an add whose 2xx answer names no account reads the list's first page once and marks each account found there `added` with a read-back `detail`, the rest `unconfirmed`) and, on a create that sent for accounts, `accounts_status` (the add's own status). A create that Sales Navigator answered with an id and whose page read back as that account list is `created` whatever happened to the accounts; a delete is `deleted` only when, after the 2xx, the list's page refuses the id. `retry_safe` is false from the moment a request left the browser, and an error or timeout after that is `create_unconfirmed`, `add_unconfirmed` or `delete_unconfirmed` (or `created` with `accounts_status: "add_unconfirmed"`), never a tool error; `invalid_request` is decided before the browser starts
- `connections`, `since`, `paging` (list_recent_connections, read by `scraping/recent_connections.py` from `/mynetwork/invite-connect/connections/`): each connection is `{name, headline, profileId, publicIdentifier, profileUrl, connectedText, connectedOn, connectedOnPrecision}`, newest first. `profileId` is the `ACoA...` id from the row's Message link (`profileUrn`), the form `invite_to_follow_page` takes; null when the row named none or two. LinkedIn exposes no connection timestamp (measured 2026-11-27: none in the document or the pagination stream), only "Connected on <date>", so `connectedOn` is an ISO day and `connectedOnPrecision` is always `day`; the words are read through an en-US table, so another locale leaves `connectedOn` null with `section_errors.connected_on` (`date_unreadable`) and stops paging after the first page. `paging: {count, pages, more, reason}` with `pages` the page loads charged (the first navigation plus one per further 10 rows, each charged before the scroll that asks for it) and `reason` one of `since`, `limit`, `complete`, `deadline`, `date_unreadable`, `page_not_loaded`, `rate_limited` (a 429 on a pagination answer, also `section_errors.connections`), an `action_limit:` or working-hours refusal, or `account_cooldown until <time>`
- `saved_search_result` (`save_sales_navigator_search` in `tools/sales_navigator_saved_search.py`, built by `scraping/sales_navigator_saved_search_payload.py`): `{url, tool, status, message, dry_run, retry_safe, search: {kind, name, url?, id?}}`. A save is two of the app's own requests, each admitted by `sales_navigator_list_guard` only when it is the plan: the results page's Save search switch (its create body carries a generated name, the seat and display labels, so it is matched by a predicate on `useCase`, keywords and the filters, never by equality) and the Saved searches panel's Edit form renaming it (matched exactly). `saved` needs both 2xx answers and a fresh panel read of that id with that name and those filters; `name_not_set` / `name_unconfirmed` mean the search exists under Sales Navigator's own name, `save_unconfirmed` / `save_unverified` that it may; `retry_safe` is false from the first request that left
- `profile: {name, headline, location, current_company, education, followers, connections, analytics?}` (get_person_profile and get_my_profile, `scraping/profile_fields.py`) — read in one `page.evaluate` off the main profile page `main_profile` just loaded, no extra navigation, and absent when the page has no top card (`[id^="com.linkedin.sdui.profile.card.ref"][id$="Topcard"]`); `sections.main_profile` is unchanged. Every field is null when not found. `headline` is the first direct paragraph of the top card's text column (another member's degree badge sits in the name row, a level down, and is skipped); `location` is the row holding the contact-info link, so null without that link rather than guessed. `current_company` / `education` are `{name, url}`: the top card's logo blocks, named by the Experience `/company/` or Education `/school/` link repeating their label (`url` a relative path); a link line's `·`-separated part counts as repeating it; by order only when both blocks are present (`url` null), else null (another member's lone block whose name no link on the main page repeats stays null: measured 2026-12-20, that page carries no Experience links). `followers` is an int and `connections` `{count, exact}` (`exact` false for "500+"), read only where LinkedIn links them, which is the viewer's own profile: on another member's page both counts are unlinked paragraphs that only their words would tell apart, so they are null. `analytics: {profile_views, post_impressions, search_appearances}` appears only on the member's own profile, with only the keys found. Counts are the first number in each link's text (",", ".", thin/no-break space grouping, K/M), measured on en-US 2026-12-20; a locale putting another number first would misread
- `references["feed"]` (get_feed only) — every entry is `kind: "feed_post"`; non-post anchors (sidebar profiles, employer logos) are filtered. URLs may carry either `/feed/update/<urn>/` (DOM-anchor-derived) or `/posts/<slug>` (SDUI-derived) form; both are valid LinkedIn permalinks. At most `num_posts` entries, and so never more than 50, the `num_posts` ceiling.

## Tests

- **Run the suite once, at the end of a session — never after each change.**
  Parts of it drive the developer's real LinkedIn session (the daemon,
  profile-lease and browser integration tests open the profile under
  `~/.linkedin-mcp/`), so every full run spends the account's rate budget.
  Measured: a session that ran the suite after each of a dozen commits got
  the account throttled. Mid-flight, verify with `uv run ruff check .`,
  `uv run ruff format --check .`, `uv run ty check`, the two `--check`
  scripts under `scripts/`, and at most the single test module that pins
  the change. Subagents follow the same rule: one full run per session, by
  whoever finishes last.
- **A test that cannot fail is not a test.** Before committing one, mutate
  the code it covers and watch it fail. A test that survives the mutation
  asserts something every implementation satisfies (a count that holds
  either way, a branch merely touched), and the usual repair is to assert
  the log line, the elapsed time, or a count scoped to the thing under
  test. Fixtures that reload on every scroll event mask a premature stop:
  slow them down until one batch lands per round, or the mutation survives
  for the wrong reason.
- **Browser-DOM tests belong where the unit suite mocks `page.evaluate`.**
  Extractor JS never executes under a mock, so a `browser_dom` test is its
  only coverage. Prefer a unit test elsewhere, and keep in mind that a
  fixture imitating LinkedIn's markup is a claim about LinkedIn, while one
  driving a synthetic container is a claim about the algorithm only.

## Hosted Agents Without a LinkedIn Session

These rules are for an agent working in a sandbox that has no LinkedIn login,
such as a Dutopilot pilot. There they take precedence over the sections that
ask for a live check or a full test run.

- **Never contact LinkedIn.** Do not start the server against a profile, log
  in, or open a LinkedIn page. Say in the PR that the live check is still open;
  the maintainer does it.
- **Never guess a page.** A ticket labelled `needs-live-page` is built only
  from a recorded, anonymised fixture that is already in the repository.
  Without one, stop and say which recording is missing. Never add a real name,
  id, message or cookie to a fixture.
- **Run only the tests that cover the change**, never the whole suite, plus
  `uv run ruff check .`, `uv run ruff format --check .` and `uv run ty check`.
  When a tool is added, removed or gets a new parameter, also run
  `tests/scraping/test_facade_contracts.py`,
  `tests/scraping/test_policy_traces.py` and `tests/test_manifest.py`.
- **Never release.** Do not change the version in `pyproject.toml`, `uv.lock`
  or a file the release bot syncs: a version bump on `main` publishes at once.
- **Regenerate generated files after merging `main`**; never merge them by
  hand.

## Verifying Bug Reports

Always verify scraping bugs end-to-end against live LinkedIn, not just code analysis. Use `uv run`, not `uvx`, so the running process reflects your workspace. Use `uvx` only for packaged distribution verification. For live Docker investigations, refresh the source session first with `uv run -m linkedin_mcp_server --login` before testing each materially different approach. Assume a valid login profile already exists at `~/.linkedin-mcp/profile/`.

```bash
# Start server
uv run -m linkedin_mcp_server --transport streamable-http --log-level DEBUG

# Initialize MCP session (grab Mcp-Session-Id from response headers)
curl -s -D /tmp/mcp-headers -X POST http://127.0.0.1:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}'

# Extract the session ID from saved headers
SESSION_ID=$(grep -i 'Mcp-Session-Id' /tmp/mcp-headers | awk '{print $2}' | tr -d '\r')

# Call a tool
curl -s -X POST http://127.0.0.1:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "Mcp-Session-Id: $SESSION_ID" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"get_person_profile","arguments":{"linkedin_username":"williamhgates","sections":"posts"}}}'
```

## Release Process

```bash
git checkout main && git pull
uv version --bump minor          # or: major, patch — updates pyproject.toml AND uv.lock
gt create -m "chore: Bump version to X.Y.Z"
gt submit                        # merge PR to trigger release workflow
```

The CI release workflow automatically updates `manifest.json`, `docker-compose.yml` and `server.json` with the new version. Do not update them manually.

Docker's catalog ([`docker/mcp-registry`](https://github.com/docker/mcp-registry))
has an entry at `servers/linkedin-mcp-server/server.yaml`, but it belongs to
the original project and names `stickerdaniel/linkedin-mcp-server`, not this
one. This project has no entry there. Listing it means a new server directory
under another name, pointing at `rimonhanna/linkedin-mcp-server`, which cannot
happen before that image is published. Docker validates an entry by pulling
the image and listing its tools over stdio, and authenticates through a
session-directory mount rather than the `LINKEDIN_COOKIE` / `USER_AGENT`
fields the original entry still advertises (`USER_AGENT` refuses to start, see
`config/loaders.py`).

`server.json` is a different registry: the official one at
`registry.modelcontextprotocol.io`, which is a service reached through
`mcp-publisher` and has no PR flow. This server has never been listed there.
Publishing is a maintainer decision rather than a release step, and it cannot
succeed before a release that carries the `mcp-name` token in `README.md` and
the `io.modelcontextprotocol.server.name` label in the `Dockerfile`: ownership
is proved against the *published* PyPI description and image config, so the
markers have to ship first and no local edit can repair an artifact already on
PyPI.

Two things about that entry are outside its own control, both measured against
Docker MCP Gateway, which converts official-registry entries into its catalog.
Neither is a reason to write the entry differently, and both are reasons not to
promise that listing alone makes the server work everywhere.

An `isSecret` variable loses its optionality on the way in, because the catalog
secret keeps only a name and an environment variable, and the add flow then
treats every converted secret as required. The three optional proxy credentials
therefore read as missing for anyone who does not use a proxy, which is nearly
everyone.

A writable host bind needs the operator to name its exact path in
`MCP_GATEWAY_DOCKER_BIND_ALLOW_WRITABLE_PATHS`. By default the gateway allows
binds only under the temporary directories and mounts those read-only, and a
separate variable widens the read-only set without making anything writable. The
session directory has to be written to, and no field in `server.json` can ask
for that.

## Commit Messages

- Follow conventional commits: `type(scope): subject`
- Types: feat, fix, docs, style, refactor, test, chore, perf, ci
- Keep subject <50 chars, imperative mood

## Development Workflow

Always read [`CONTRIBUTING.md`](CONTRIBUTING.md) before filing an issue or working on this repository.

- Write a short synthetic prompt that would reproduce the PR diff if given to a fresh Claude Code session. Don't copy the user's first message — distill the conversation into a single instruction that captures the full scope of changes. This tells the maintainer what was intended, which is often more useful than reviewing the full diff. Use a Markdown blockquote under a `## Synthetic prompt` heading, followed by the model attribution:
  ```
  ## Synthetic prompt

  > Add `skills` and `projects` sections to `get_person_profile`, following the certifications PR pattern. Update fields, tests, docs, and manifest.

  Generated with <model name and version>
  ```
- When implementing a new feature/fix:
  1. Check open issues. If no issue exists, create one following the templates in `.github/ISSUE_TEMPLATE/`. Fill in every section; delete optional sections if not applicable.
  2. Branch from `main`: `feature/issue-number-short-description`
  3. Implement and test
  4. Update README.md and docs/docker-hub.md if relevant
  5. Create a draft PR; only convert to regular PR when ready to merge
  6. Review with AI agents first, then manual review. PRs are squash-merged into `main` (one commit per PR), so keep the PR title as the conventional-commit subject; commits within a PR are for review only.

### Submitting

`gt submit` opens one PR per branch in the stack. To ship a multi-commit change
as a single PR, keep it on one branch and use `gh pr create`.

### Merging a stack

Use `gt merge`, which merges every PR from `main` up to the current branch in
one operation. Do not merge a stack one PR at a time with `gh pr merge`.

The repository deletes the head branch on merge, and that races GitHub's
retargeting of the PR above. Measured twice, both times two seconds apart:
merging the middle PR deleted its branch, and the PR on top of it was closed
before its base could be moved to `main`. A PR closed that way cannot be
reopened or retargeted, so the only way back is to recreate it, which loses its
review history.

If a stacked PR does get closed this way, rebase its branch onto `main`,
force-push with a lease, open a replacement, and leave a comment on the closed
one pointing at it.

## PR Reviews

Greptile reviews no draft on its own, so converting the PR out of draft is
what starts the first pass. A session that opens a draft and then waits for
the bot waits forever.

A later push to a non-draft PR is reviewed again, but Greptile edits its
existing comment instead of posting a new one. A check that looks for a new
comment therefore finds nothing and reads exactly like a pass that never
ran. Verify that its `Last reviewed commit` SHA equals the PR's current head;
a timestamp cannot associate an edit with a pushed revision.

Greptile posts initial reviews as PR review comments, but follow-ups as **issue comments**. Always check both.

```bash
gh api repos/{owner}/{repo}/pulls/{pr}/reviews    # initial reviews
gh api repos/{owner}/{repo}/pulls/{pr}/comments   # inline comments
gh api repos/{owner}/{repo}/issues/{pr}/comments   # follow-up reviews

# A re-review after a push edits the existing comment. Prove which head it saw.
sha='^[0-9a-f]{40}$'
head=$(gh pr view {pr} --json headRefOid --jq .headRefOid) &&
reviewed=$(gh api repos/{owner}/{repo}/issues/{pr}/comments \
  --jq '[.[]
         | select(.user.login == "greptile-apps[bot]")
         | select(.body | contains("Last reviewed commit:"))
         | .body
         | capture("Last reviewed commit:.*?/commit/(?<sha>[0-9a-f]{40})").sha]
        | last') &&
printf '%s\n' "$head" | grep -Eq "$sha" &&
printf '%s\n' "$reviewed" | grep -Eq "$sha" &&
test "$reviewed" = "$head"
```

## btca

When you need up-to-date information about technologies used in this project, use the `btca-local` skill to search the actual source repos. `btca.config.jsonc` is the resource registry; every resource is pre-cloned at `~/.btca/agent/sandbox/<resourceName>` (e.g. `fastmcp`, `playwrightPython`). "Use btca with `<resource>` resource" means: search that clone. If a resource is missing from the sandbox, clone it with the url and branch from the manifest (the skill's "clone main by default" does not apply to registered resources).

**New dependencies:** When adding a new dependency, always add its repo to `btca.config.jsonc` (verify the default branch first: `gh api repos/OWNER/REPO --jq '.default_branch'`) and clone it into the sandbox. Resource names are shared across projects in the sandbox, so pick a name that identifies the repo unambiguously (`playwrightPython`, not `playwright`).
