"""
The unified inbox: one row, and one chat, per person across LinkedIn messaging
and Sales Navigator.

Composes the existing inbox and conversation reads, one after the other through
the same extractor (so its pacing and read-state guards apply), and merges what
they return. Read-only: no read marks a conversation read.
"""

import logging
import time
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
    InvalidReferenceError,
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
from linkedin_mcp_server.scraping.identifiers import (
    normalize_sales_thread_id,
    normalize_thread_id,
)
from linkedin_mcp_server.scraping.unified_inbox import (
    Source,
    ThreadRef,
    build_unified_conversation,
    build_unified_inbox,
)
from linkedin_mcp_server.tools.sales_navigator import _deadline
from linkedin_mcp_server.ui import CARD_URI

logger = logging.getLogger(__name__)

_TOOL = "get_unified_inbox"
_CONVERSATION_TOOL = "get_unified_conversation"
_MAX_THREADS = 5


def _next_read_skipped(previous: dict[str, Any] | Exception) -> Exception | None:
    """Why no further read may run after ``previous`` in this call, if so.

    Every further page load counts against an account LinkedIn throttled,
    restricted or that this server paused, so each of those stops the call.
    """
    if isinstance(previous, RateLimitError):
        return RateLimitError(
            "Not read: LinkedIn rate-limited an earlier read in this call."
        )
    if isinstance(previous, AccountRestrictedError):
        return AccountRestrictedError(
            "Not read: LinkedIn restricted the account earlier in this call."
        )
    if isinstance(previous, AccountCooldownError):
        return previous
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
    """Register the unified inbox tools with the MCP server."""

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
        List recent LinkedIn and Sales Navigator chats, one row per person. Read-only.

        Reads the LinkedIn messaging inbox, then the Sales Navigator inbox (one
        page load each, up to limit conversations from each), newest first.
        Someone with threads in both, or several in one, is one row listing its
        threads. Unread conversations stay unread. A source that fails
        (no Sales Navigator seat, for one) is reported in section_errors and
        the other source is still returned. A rate limit, account restriction
        or account cooldown on the LinkedIn read skips the Sales Navigator
        read; a cooldown during the Sales Navigator read keeps the LinkedIn
        rows. Do not retry before a reported cooldown ends.

        Threads are joined only when the numeric member id proves they are with
        the same person, never by name; group chats stay on their own. A thread
        older than the newest limit in its inbox is not seen, so a row may miss
        one: raise limit to look further back.

        Args:
            ctx: FastMCP context for progress reporting
            limit: Maximum conversations read from each inbox (1-100, default 20)

        Returns:
            Dict with url, sections (inbox -> one line per person), marked_read
            (only when LinkedIn confirmed a mark-read anyway),
            conversations (newest first: sources, threads [source
            linkedin|sales_navigator, id, lastActivityAt, unread, preview],
            participants [name, memberId, profileId and/or leadId],
            lastActivityAt, unread, preview, participantsUnconfirmed when a
            LinkedIn row could not prove its participants by id) and, when a
            source failed or stopped early, section_errors keyed by source. To
            read a person's whole chat, pass the memberId and the thread ids to
            get_unified_conversation.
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

            skipped = _next_read_skipped(results["linkedin"])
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

    conversation_timeout = max(
        tool_timeout, PER_TOOL_TIMEOUT_SECONDS[_CONVERSATION_TOOL]
    )

    @mcp.tool(
        timeout=conversation_timeout,
        title="Get Unified Conversation",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"messaging", "sales_navigator", "scraping"},
        exclude_args=["extractor"],
        app=AppConfig(resource_uri=CARD_URI),
    )
    async def get_unified_conversation(
        ctx: Context,
        member_id: Annotated[int, Field(gt=0)],
        linkedin_thread_ids: Annotated[
            list[str] | None, Field(max_length=_MAX_THREADS)
        ] = None,
        sales_navigator_thread_ids: Annotated[
            list[str] | None, Field(max_length=_MAX_THREADS)
        ] = None,
        extractor: Any | None = None,
    ) -> dict[str, Any]:
        """
        Read one person's LinkedIn and Sales Navigator threads as one chat. Read-only.

        Takes a row of get_unified_inbox: the person's memberId and the ids of
        its threads. Reads the threads one after the other and merges their
        messages oldest first; a message both inboxes hold appears once. Unread
        conversations stay unread. A thread that is not proven by member id to
        be one-to-one with this person is left out and reported. A rate limit,
        account restriction, cooldown or the call's time limit stops the reads
        that remain. Do not
        retry before a reported cooldown ends.

        Args:
            ctx: FastMCP context for progress reporting
            member_id: The person's numeric memberId from get_unified_inbox
            linkedin_thread_ids: Ids of the threads whose source is linkedin (up to 5)
            sales_navigator_thread_ids: Ids of the threads whose source is sales_navigator (up to 5)

        Returns:
            Dict with url, sections (conversation -> text), conversation
            (memberId, name, threads [source, id, history, markedRead only when
            LinkedIn confirmed a mark-read anyway], messages oldest
            first [source, id, sentAt, fromViewer, senderName, body, subject,
            inmail]; fromViewer is null when the sender is not named by id)
            and, for a thread not read or left out, section_errors keyed
            <source>.<thread id>. Only recent messages of each thread are
            read; its history says how far. To reply, use the tool of the
            thread's own source.
        """
        try:
            refs: list[ThreadRef] = [
                {"source": "linkedin", "id": normalize_thread_id(value)}
                for value in linkedin_thread_ids or []
            ] + [
                {"source": "sales_navigator", "id": normalize_sales_thread_id(value)}
                for value in sales_navigator_thread_ids or []
            ]
            # One thread named twice (an id and its URL) is read once.
            refs = [ref for i, ref in enumerate(refs) if ref not in refs[:i]]
            if not refs:
                raise InvalidReferenceError(
                    "Provide at least one of linkedin_thread_ids or "
                    "sales_navigator_thread_ids"
                )
            deadline = _deadline(conversation_timeout)
            extractor = extractor or await get_ready_extractor(
                ctx, tool_name=_CONVERSATION_TOOL
            )
            logger.info("Fetching unified conversation (%d threads)", len(refs))
            reads: list[tuple[ThreadRef, dict[str, Any] | Exception]] = []
            skipped: Exception | None = None
            slowest = 0.0
            for done, ref in enumerate(refs):
                started = time.monotonic()
                if skipped is None and done and started + slowest > deadline:
                    skipped = LinkedInScraperException(
                        "Not read: the time limit of this call was reached."
                    )
                if skipped is not None:
                    reads.append((ref, skipped))
                    continue
                await ctx.report_progress(
                    progress=100 * done // len(refs),
                    total=100,
                    message=f"Loading thread {done + 1} of {len(refs)}",
                )
                outcome: dict[str, Any] | Exception
                try:
                    if ref["source"] == "linkedin":
                        outcome = await extractor.get_conversation(
                            linkedin_username=None, thread_id=ref["id"], index=0
                        )
                    else:
                        outcome = await extractor.get_sales_navigator_conversation(
                            ref["id"], None, 0, deadline=deadline
                        )
                except AuthenticationError:
                    raise
                except (LinkedInScraperException, AccountCooldownError) as e:
                    logger.warning("Unified conversation: a thread failed: %s", e)
                    outcome = e
                slowest = max(slowest, time.monotonic() - started)
                reads.append((ref, outcome))
                skipped = _next_read_skipped(outcome)

            await ctx.report_progress(progress=100, total=100, message="Complete")
            return build_unified_conversation(member_id, reads)

        except AuthenticationError as e:
            try:
                await handle_auth_error(e, ctx)
            except Exception as relogin_exc:
                raise_tool_error(relogin_exc, _CONVERSATION_TOOL)
        except Exception as e:
            raise_tool_error(e, _CONVERSATION_TOOL)  # NoReturn
