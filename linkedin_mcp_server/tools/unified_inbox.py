"""
The unified inbox: LinkedIn messaging and the Sales Navigator inbox in one list.

Composes the two existing inbox reads, one after the other through the same
extractor (one page load each, so its pacing and read-state guards apply), and
merges their rows. Read-only: neither read marks a conversation read.
"""

import logging
from datetime import datetime, timezone
from typing import Annotated, Any

from fastmcp import Context, FastMCP
from fastmcp.apps import AppConfig
from pydantic import Field

from linkedin_mcp_server.config.schema import (
    DEFAULT_TOOL_TIMEOUT_SECONDS,
    PER_TOOL_TIMEOUT_SECONDS,
)
from linkedin_mcp_server.core.exceptions import (
    AccountRestrictedError,
    AuthenticationError,
    LinkedInScraperException,
    RateLimitError,
)
from linkedin_mcp_server.dependencies import get_ready_extractor, handle_auth_error
from linkedin_mcp_server.error_handler import raise_tool_error
from linkedin_mcp_server.exceptions import AccountCooldownError
from linkedin_mcp_server.pacing import (
    JobStore,
    account_cooldown_disabled,
    cooldown_resume_at,
)
from linkedin_mcp_server.scraping.unified_inbox import Source, build_unified_inbox
from linkedin_mcp_server.tools.sales_navigator import _deadline
from linkedin_mcp_server.ui import CARD_URI

logger = logging.getLogger(__name__)

_TOOL = "get_unified_inbox"


def _sales_navigator_skipped(linkedin: dict[str, Any] | Exception) -> Exception | None:
    """Why the Sales Navigator read must not run after the LinkedIn read, if so.

    Every further page load counts against an account LinkedIn throttled,
    restricted or that this server paused, so each of those stops the call.
    """
    if isinstance(linkedin, RateLimitError):
        return RateLimitError(
            "Not read: LinkedIn rate-limited the LinkedIn inbox read."
        )
    if isinstance(linkedin, AccountRestrictedError):
        return AccountRestrictedError(
            "Not read: LinkedIn restricted the account during the LinkedIn inbox read."
        )
    if isinstance(linkedin, AccountCooldownError):
        return linkedin
    if account_cooldown_disabled():
        return None
    try:
        resume_at = cooldown_resume_at(JobStore(), datetime.now(timezone.utc))
    except Exception:
        logger.debug("Could not read the account cooldown", exc_info=True)
        return None
    if resume_at is None:
        return None
    return AccountCooldownError(
        resume_at, reason="the account began cooling down during this call"
    )


def register_unified_inbox_tools(
    mcp: FastMCP, *, tool_timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS
) -> None:
    """Register get_unified_inbox with the MCP server."""

    # Two inbox reads in one call; a larger configured value wins.
    timeout = max(tool_timeout, PER_TOOL_TIMEOUT_SECONDS[_TOOL])

    @mcp.tool(
        timeout=timeout,
        title="Get Unified Inbox",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"messaging", "sales_navigator", "scraping"},
        exclude_args=["extractor"],
        app=AppConfig(resource_uri=CARD_URI),
    )
    async def get_unified_inbox(
        ctx: Context,
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
        extractor: Any | None = None,
    ) -> dict[str, Any]:
        """
        List recent LinkedIn and Sales Navigator conversations in one list. Read-only.

        Reads the LinkedIn messaging inbox, then the Sales Navigator inbox (one
        page load each, up to limit conversations from each), and merges them
        newest first. Unread conversations stay unread. A source that fails
        (no Sales Navigator seat, for one) is reported in section_errors and
        the other source is still returned. A rate limit, account restriction
        or account cooldown on the LinkedIn read skips the Sales Navigator
        read; a cooldown during the Sales Navigator read keeps the LinkedIn
        rows. Do not retry before a reported cooldown ends.

        People are grouped only when the numeric member id proves two
        conversations are with the same member; a matching name never groups.

        Args:
            ctx: FastMCP context for progress reporting
            limit: Maximum conversations read from each inbox (1-100, default 20)

        Returns:
            Dict with url, sections (inbox -> one line per conversation),
            conversations (newest first: source linkedin|sales_navigator, id,
            participants [name, memberId, profileId or leadId], lastActivityAt,
            unread, preview, participantsUnconfirmed when a LinkedIn row could
            not prove its participants by id), people (memberId, name, sources, conversations
            [source, id]) and, when a source failed or stopped early,
            section_errors keyed by source. A linkedin id is a thread_id for
            get_conversation; a sales_navigator id is one for
            get_sales_navigator_conversation.
        """
        try:
            deadline = _deadline(timeout)
            extractor = extractor or await get_ready_extractor(ctx, tool_name=_TOOL)
            logger.info("Fetching unified inbox (limit=%d)", limit)
            results: dict[Source, dict[str, Any] | Exception] = {}

            await ctx.report_progress(
                progress=0, total=100, message="Loading LinkedIn inbox"
            )
            try:
                results["linkedin"] = await extractor.get_inbox(limit=limit)
            except AuthenticationError:
                raise
            except (LinkedInScraperException, AccountCooldownError) as e:
                logger.warning("Unified inbox: LinkedIn inbox failed: %s", e)
                results["linkedin"] = e

            skipped = _sales_navigator_skipped(results["linkedin"])
            if skipped is not None:
                results["sales_navigator"] = skipped
            else:
                await ctx.report_progress(
                    progress=50, total=100, message="Loading Sales Navigator inbox"
                )
                try:
                    results[
                        "sales_navigator"
                    ] = await extractor.get_sales_navigator_inbox(
                        limit, "all", deadline=deadline
                    )
                except AuthenticationError:
                    raise
                except (LinkedInScraperException, AccountCooldownError) as e:
                    # A cooldown keeps the LinkedIn rows already paid for; the
                    # call is not retried, so nothing more is spent.
                    logger.warning("Unified inbox: Sales Navigator inbox failed: %s", e)
                    results["sales_navigator"] = e

            await ctx.report_progress(progress=100, total=100, message="Complete")
            return build_unified_inbox(results)

        except AuthenticationError as e:
            try:
                await handle_auth_error(e, ctx)
            except Exception as relogin_exc:
                raise_tool_error(relogin_exc, _TOOL)
        except Exception as e:
            raise_tool_error(e, _TOOL)  # NoReturn
