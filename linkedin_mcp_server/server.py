"""
FastMCP server implementation for LinkedIn integration with tool registration.

Creates and configures the MCP server with comprehensive LinkedIn tool suite including
person profiles, company data, job information, and session management capabilities.
"""

import asyncio
import hashlib
import hmac
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator

from fastmcp import FastMCP

# fastmcp's own AccessToken, not the SDK's: it subclasses it to carry the JWT
# claims (`fastmcp/server/auth/auth.py:54`), and returning the base class from
# an override narrows what every caller downstream was promised.
from fastmcp.server.auth.auth import AccessToken, AuthProvider, TokenVerifier
from fastmcp.server.lifespan import lifespan

from linkedin_mcp_server import __version__
from linkedin_mcp_server.audit_log import AuditLogMiddleware, STATIC_TOKEN_CLIENT_ID
from linkedin_mcp_server.bootstrap import (
    get_runtime_policy,
    initialize_bootstrap,
    report_retained_browser_revisions_if_ready,
    start_background_browser_setup_if_needed,
    stop_background_browser_setup,
)
from linkedin_mcp_server.config.schema import DEFAULT_TOOL_TIMEOUT_SECONDS
from linkedin_mcp_server.drivers.browser import (
    close_browser,
    watch_for_handoff_requests,
)
from linkedin_mcp_server.daemon_auth import (
    FrontendAuthRepairMiddleware,
    OwnerAuthSignalMiddleware,
)
from linkedin_mcp_server.error_handler import raise_tool_error
from linkedin_mcp_server.sequential_tool_middleware import (
    SequentialToolExecutionMiddleware,
)
from linkedin_mcp_server.server_role import (
    ServerRole,
    process_role,
    set_process_role,
)
from linkedin_mcp_server.tool_failure_middleware import ToolFailureMiddleware
from linkedin_mcp_server.update_check import UpdateNoticeMiddleware
from linkedin_mcp_server.tools.campaign_manager import register_campaign_manager_tools
from linkedin_mcp_server.tools.campaign_manager_actions import (
    register_campaign_manager_action_tools,
)
from linkedin_mcp_server.tools.company import register_company_tools
from linkedin_mcp_server.tools.company_page import register_company_page_tools
from linkedin_mcp_server.tools.connections import register_connection_tools
from linkedin_mcp_server.tools.company_enrichment import (
    register_company_enrichment_tools,
)
from linkedin_mcp_server.tools.enrichment import register_enrichment_tools
from linkedin_mcp_server.tools.feed import register_feed_tools
from linkedin_mcp_server.tools.job import register_job_tools
from linkedin_mcp_server.tools.messaging import register_messaging_tools
from linkedin_mcp_server.tools.person import register_person_tools
from linkedin_mcp_server.tools.post import register_post_tools
from linkedin_mcp_server.tools.sales_navigator import register_sales_navigator_tools
from linkedin_mcp_server.tools.sales_navigator_inbox import (
    register_sales_navigator_inbox_tools,
)
from linkedin_mcp_server.tools.sales_navigator_inbox_actions import (
    register_sales_navigator_inbox_action_tools,
)
from linkedin_mcp_server.tools.unified_inbox import register_unified_inbox_tools
from linkedin_mcp_server.tools.sales_navigator_lists import (
    register_sales_navigator_list_tools,
)
from linkedin_mcp_server.tools.sales_navigator_saved_search import (
    register_sales_navigator_saved_search_tools,
)
from linkedin_mcp_server.ui import register_ui_resources

if TYPE_CHECKING:
    from linkedin_mcp_server.daemon_proxy import DaemonProxyBackend

logger = logging.getLogger(__name__)


# Sent on initialize to every client, plugin or not, and for every role: a
# proxy registers no tools of its own but is what the client talks to. The
# pacing paragraph is the one that matters most. Throttling and logouts were
# measured to follow retry bursts after a throttle signal, not daily volume.
_SERVER_INSTRUCTIONS = """\
Use these tools only for what the user asked about on LinkedIn, and read the
smallest thing that answers the request. Collect profiles or companies in bulk
only when the user asked for it, and then only through the enrichment tools
(start_enrichment_job, run_enrichment_bunch, enrich_companies,
enrich_company_deep), never by looping the single-item tools.

send_message, reply_to_conversation, send_sales_navigator_message,
reply_to_sales_navigator_conversation, connect_with_person,
withdraw_invitations and invite_to_follow_page act as the user. Use them only
for the recipient and text the user approved; when asked for a draft, reply with the text instead. If a write's outcome is unknown, ask the
user to check LinkedIn before acting again. A Sales Navigator InMail spends a
credit: set spend_inmail_credit only when the user approved spending one. Call
invite_to_follow_page with confirm_send false first and invite only the people
the user approved.

update_campaign, set_campaign_status, update_campaign_targeting,
create_campaign_draft, add_post_to_campaign, create_company_list_audience and
create_saved_audience change the user's ad account and can spend money: call
them with confirm_send false first, show the user the planned change, and
confirm only what they approved.

create_sales_navigator_account_list, add_accounts_to_sales_navigator_list,
delete_sales_navigator_account_list and save_sales_navigator_search change
the user's Sales Navigator lists and saved searches: call them with
confirm_send false first and confirm only what the user approved.

Calls are paced and run one at a time on purpose. If a tool reports a rate
limit, an account cooldown or a pacing cap, do not retry or work around it:
every retry counts against the account. Tell the user when it lifts. An
enrichment job the user started is not abandoned for this; call it again no
sooner than the next_run_after or next_run_after_seconds it returned.

If LinkedIn asks for a captcha or other verification, ask the user to complete
it in the browser, then continue when they say so.

Report what the tools returned, and say when a result may be incomplete.
"""


class _StaticTokenAuth(TokenVerifier):
    """Accepts exactly the one token the owner published, and nothing else.

    A whole OAuth flow would be ceremony here: both ends are this installation,
    the token is minted at startup, never reused, and written to a file only
    this account can read. What it has to be is unguessable and compared without
    leaking where two tokens diverge, which is what the digest comparison below
    is for.
    """

    def __init__(self, token: str) -> None:
        super().__init__()
        # A digest rather than the token, so the verifier's own repr does not
        # carry the credential — the surrounding code logs whole objects at
        # DEBUG and users paste those logs into issue reports.
        #
        # Deliberately not claimed: that this keeps the token out of the
        # process. It does not. The owner holds it to serve the stand-down
        # route, and every accepted request builds an AccessToken around it.
        # Anything able to read this process's memory has already won, and the
        # token is the least of what it finds there.
        self._expected = hashlib.sha256(token.encode()).digest()

    async def verify_token(self, token: str) -> AccessToken | None:
        if not hmac.compare_digest(
            self._expected, hashlib.sha256(token.encode()).digest()
        ):
            return None
        return AccessToken(token=token, client_id=STATIC_TOKEN_CLIENT_ID, scopes=[])


@lifespan
async def browser_lifespan(app: FastMCP) -> AsyncIterator[dict[str, Any]]:
    """Manage browser lifecycle — cleanup on shutdown.

    Derived runtime durability must not depend on this hook. Docker runtime
    sessions are checkpoint-committed when they are created.
    """
    del app
    logger.info("LinkedIn MCP Server starting...")
    initialize_bootstrap(get_runtime_policy())
    handoff_watch: asyncio.Task[None] | None = None
    try:
        # A detached owner must become attachable before it starts any managed
        # installer descendants. Its first browser-backed tool starts setup through
        # the ordinary readiness gate; a direct server keeps the eager install.
        if process_role() is ServerRole.OWNER:
            report_retained_browser_revisions_if_ready()
        else:
            await start_background_browser_setup_if_needed()
        # Hands the browser to another process that asks for it, and closes it when
        # idle. Both need a timer: once tool calls stop arriving, nothing else would
        # ever notice a waiter.
        handoff_watch = asyncio.create_task(
            watch_for_handoff_requests(), name="linkedin-profile-handoff"
        )
        yield {}
    finally:
        logger.info("LinkedIn MCP Server shutting down...")
        try:
            if handoff_watch is not None:
                handoff_watch.cancel()
                try:
                    await handoff_watch
                except asyncio.CancelledError:
                    # Only the cancellation we just asked for is ours to absorb.
                    # While the watcher winds down, one aimed at this task arrives
                    # as the same exception, and a bare pass would swallow it,
                    # leaving whoever asked us to stop with a teardown that
                    # reported success. cancelling() counts the requests made
                    # against *this* task, which is what tells the two apart.
                    task = asyncio.current_task()
                    if task is not None and task.cancelling():
                        raise
                except Exception:
                    # A poller that already died re-raises here. Swallowing it keeps
                    # shutdown on course; leaving Chromium running on the shared
                    # profile is the corruption this whole mechanism exists to
                    # prevent, and it matters more than the reason the poll failed.
                    logger.warning("Profile handoff watcher failed", exc_info=True)
        finally:
            # Setup is owned by this lifespan. This also covers cancellation while
            # direct-server startup is still waiting on its shared readiness task.
            try:
                await stop_background_browser_setup()
            finally:
                # A BaseException from either background task still closes the
                # browser; it is no reason to abandon the shared profile.
                await close_browser()


def create_mcp_server(
    *,
    tool_timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS,
    role: ServerRole = ServerRole.DIRECT,
    auth_token: str | None = None,
    oauth: AuthProvider | None = None,
    audit_log_path: Path | None = None,
    proxy_backend: "DaemonProxyBackend | None" = None,
) -> FastMCP:
    """Create and configure the MCP server with all LinkedIn tools.

    *role* selects which parts belong to this process. It defaults to
    :attr:`ServerRole.DIRECT`, which is exactly the historical server, so every
    existing caller keeps what it had.

    *auth_token* is the bearer token a daemon owner requires. Only an owner has
    one: it listens on a loopback port that every process on the machine can
    reach, and a browser the user merely points at a page can reach it too.

    *proxy_backend* is the owner a proxy forwards to, held as an object rather
    than as a bare attachment because which owner that is can change: an upgrade
    replaces one, and a proxy that captured the address at startup would keep
    using it. The two credentials are kept apart on purpose and must not be
    conflated: *auth_token* is what an owner *demands* of callers, while the
    backend's token is what a proxy *presents* to one.

    *oauth* is the sign-in provider of a direct HTTP server shared by people
    (``oauth.build_oauth_provider``). It and *auth_token* never apply together:
    the owner's token is for this installation's own frontends, the provider
    for people, and a server holding both would have to pick one per request.

    *audit_log_path* records every tool call this process runs to that file;
    None records nothing.
    """
    if oauth is not None and (auth_token is not None or role is not ServerRole.DIRECT):
        # Refused rather than resolved by precedence: whichever one lost would
        # be an authentication the caller believed was in force.
        raise ValueError(
            "Sign-in applies to a direct HTTP server only, never alongside the "
            "daemon owner's token"
        )
    if auth_token is not None and role is not ServerRole.OWNER:
        # A token on a stdio server protects nothing — there is no port to
        # protect — and passing one is a caller that believes it built the
        # owner. Refused rather than ignored, because the mistake it describes
        # is an endpoint that was meant to be authenticated.
        raise ValueError(
            f"Only a daemon owner authenticates requests, not {role.value}"
        )
    if role is ServerRole.PROXY and proxy_backend is None:
        # A proxy registers no tools of its own, so without an owner it would
        # serve an empty tool list and look like a server whose tools vanished.
        raise ValueError(
            "A proxy has no tools of its own and needs an owner to forward to"
        )
    if proxy_backend is not None and role is not ServerRole.PROXY:
        # Only a proxy forwards. Accepting an owner here would mean a server that
        # was handed a bearer token for a shared browser and quietly ignored it.
        raise ValueError(f"Only a proxy forwards to an owner, not {role.value}")

    # The role is also process state, because the auth gates live in `bootstrap`
    # and are reached from a tool body with no server to ask (`server_role`).
    # Claimed here rather than left to the entry points: anything may call this
    # function directly, and a caller that built an OWNER while the process was
    # still unclaimed would get an owner with every auth gate switched off, which
    # is a detached process opening a login window nobody can see.
    #
    # The claim refuses a second, different role rather than applying it. That
    # check lives in `set_process_role` so every entry point is covered by one
    # rule, including the owner's, which claims OWNER before it ever gets here.
    set_process_role(role)

    mcp = FastMCP(
        "linkedin-mcp-server-suite",
        version=__version__,
        # Selected here rather than gated inside, because for a proxy every step
        # of it is wrong: it would install a Chromium this process never opens,
        # and then claim to be closing a browser it never had.
        lifespan=browser_lifespan if role.drives_browser else None,
        mask_error_details=True,
        instructions=_SERVER_INSTRUCTIONS,
        auth=_StaticTokenAuth(auth_token) if auth_token is not None else oauth,
    )
    # First, so outermost of everything below: a call that is queued behind
    # the serializing middleware and cancelled there, or refused by it, still
    # leaves its line. Only where the tools run; a proxy's calls are recorded
    # by the owner it forwards them to.
    if audit_log_path is not None and role.drives_browser:
        mcp.add_middleware(AuditLogMiddleware(audit_log_path))
    # Added before the serializing middleware below, which makes it the outer one.
    # An inner position would work: `close_browser` does not consult the in-flight
    # count, so quiescence succeeds from there, and the lease reference the inner
    # layer holds is released in its own `finally`. Outside is preferred because
    # the marker reports whether the profile is still held, and from inside that
    # answer would describe the layer below rather than the process.
    if role is ServerRole.OWNER:
        mcp.add_middleware(OwnerAuthSignalMiddleware())
        # Before the serializing middleware below, which puts it outside. That
        # is the whole point rather than a detail: a call spends most of its
        # life queued, and a frontend that gives up while its call is still
        # waiting its turn is the commonest way to end up with work nobody
        # wants. Inside, a call would only become cancellable once it already
        # had the browser.
        from linkedin_mcp_server.daemon_liveness import OwnerCallLivenessMiddleware

        mcp.add_middleware(OwnerCallLivenessMiddleware())
    # The other half, and only ever on the process that has a user in front of it.
    if role is ServerRole.PROXY:
        # Handed the same budget every tool here is given, rather than reading it
        # from the configuration singleton. The two agree for a server `cli_main`
        # built, which loaded that configuration first, and need not for one
        # constructed directly: measured at `tool_timeout=1.2` with no
        # configuration installed, the repair budgeted itself 149.8 seconds of a
        # 1.2-second call from the singleton's default.
        mcp.add_middleware(FrontendAuthRepairMiddleware(tool_timeout=tool_timeout))
        # After the repair, which keeps that one outermost. The order decides how
        # the two compose: a call and the replay a sign-in triggers each get
        # their own liveness wrapper, rather than one wrapper around the pair.
        # The other way round, an owner that departed between the two would leave
        # the replay unrecoverable.
        from linkedin_mcp_server.daemon_proxy import (
            FrontendCallHeartbeatMiddleware,
            FrontendOwnerRecoveryMiddleware,
        )

        assert proxy_backend is not None  # the role check above established it
        mcp.add_middleware(FrontendOwnerRecoveryMiddleware(proxy_backend))
        # Innermost of the three, which is what makes a replay behave: a call the
        # recovery middleware runs again enters here a second time and gets its
        # own identifier and its own heartbeats, against whichever owner it is
        # talking to now.
        mcp.add_middleware(FrontendCallHeartbeatMiddleware(proxy_backend))
    # Profile ownership belongs to whoever launches Chromium. A process that
    # only forwards calls must not take the lease: it would either block itself
    # until its own timeout, or take the lease and leave the process that
    # actually needs it waiting for one held by a caller that never uses it.
    if role.drives_browser:
        mcp.add_middleware(SequentialToolExecutionMiddleware())
        # Only where the tools run: a proxy's masked errors are the owner's
        # loss, which `daemon_proxy` classifies by their cause.
        mcp.add_middleware(ToolFailureMiddleware())
    # The notice is appended to one tool result per process, so it belongs
    # wherever a user reads results. On a shared owner it would reach whichever
    # client happened to call first and nobody after that, however many clients
    # attach over the owner's life.
    if role.faces_a_client:
        mcp.add_middleware(UpdateNoticeMiddleware())

    if proxy_backend is not None:
        from linkedin_mcp_server.daemon_proxy import create_proxy_provider

        mcp.add_provider(
            create_proxy_provider(proxy_backend, tool_timeout=tool_timeout)
        )
        # Not the default, which is "warn": a failing provider is logged and
        # skipped, and for a server whose *only* provider this is, that turns a
        # dead owner into an empty tool list with no explanation. Measured on
        # 3.4.4 — `tools/list` returned `[]` and the call that followed failed as
        # an unknown tool. A transport failure has to look like one.
        mcp.provider_error_strategy = "raise"

    # Every role, a proxy included: the card is static HTML, so a proxy serves
    # its own copy rather than forwarding the read to an owner.
    register_ui_resources(mcp)

    # Every local registration below drives Chromium, so a proxy takes none of
    # them and serves the owner's through the provider above instead.
    if role.drives_browser:
        register_person_tools(mcp, tool_timeout=tool_timeout)
        register_company_tools(mcp, tool_timeout=tool_timeout)
        register_company_page_tools(mcp, tool_timeout=tool_timeout)
        register_connection_tools(mcp, tool_timeout=tool_timeout)
        register_job_tools(mcp, tool_timeout=tool_timeout)
        register_messaging_tools(mcp, tool_timeout=tool_timeout)
        register_feed_tools(mcp, tool_timeout=tool_timeout)
        register_post_tools(mcp, tool_timeout=tool_timeout)
        register_campaign_manager_tools(mcp, tool_timeout=tool_timeout)
        register_campaign_manager_action_tools(mcp, tool_timeout=tool_timeout)
        register_sales_navigator_tools(mcp, tool_timeout=tool_timeout)
        register_sales_navigator_inbox_tools(mcp, tool_timeout=tool_timeout)
        register_sales_navigator_inbox_action_tools(mcp, tool_timeout=tool_timeout)
        register_unified_inbox_tools(mcp, tool_timeout=tool_timeout)
        register_sales_navigator_list_tools(mcp, tool_timeout=tool_timeout)
        register_sales_navigator_saved_search_tools(mcp, tool_timeout=tool_timeout)
        register_enrichment_tools(mcp, tool_timeout=tool_timeout)
        register_company_enrichment_tools(mcp, tool_timeout=tool_timeout)

        # Inside the gate with the rest, and easy to miss because it is the one
        # tool defined here rather than in a `register_*` call. Left out of the
        # gate it would collide with the forwarded tool of the same name and
        # close a browser this process does not have.
        @mcp.tool(
            timeout=tool_timeout,
            title="Close Session",
            annotations={"destructiveHint": True},
            tags={"session"},
        )
        async def close_session() -> dict[str, Any]:
            """Close the current browser session and clean up resources."""
            try:
                await close_browser()
                return {
                    "status": "success",
                    "message": "Successfully closed the browser session and cleaned up resources",
                }
            except Exception as e:
                raise_tool_error(e, "close_session")  # NoReturn

    return mcp
