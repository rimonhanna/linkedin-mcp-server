"""
LinkedIn messaging tools.

Provides inbox listing, conversation reading, message search, sending, and
replying in an existing thread.
"""

import logging
import time
from datetime import datetime
from typing import Annotated, Any

import anyio
from fastmcp import Context, FastMCP
from fastmcp.apps import AppConfig
from pydantic import Field, StringConstraints

from linkedin_mcp_server.callbacks import MCPContextProgressCallback
from linkedin_mcp_server.config.schema import (
    DEFAULT_TOOL_TIMEOUT_SECONDS,
    PER_TOOL_TIMEOUT_SECONDS,
)
from linkedin_mcp_server.core.exceptions import (
    AuthenticationError,
    InvalidReferenceError,
)
from linkedin_mcp_server.debug_trace import retain_trace_for_failed_action
from linkedin_mcp_server.dependencies import get_ready_extractor, handle_auth_error
from linkedin_mcp_server.error_handler import raise_tool_error
from linkedin_mcp_server.pacing import (
    MESSAGES,
    JobStore,
    record_action,
    refuse_action,
    request_arrived_at,
)
from linkedin_mcp_server.scraping.contracts import (
    SEND_INTERRUPTED_WARNING,
    before_the_reply_deadline,
    refuse_an_invalid_message,
    refuse_an_invalid_reply,
)
from linkedin_mcp_server.scraping.identifiers import (
    normalize_person_identifier,
    normalize_profile_urn,
    normalize_thread_id,
)
from linkedin_mcp_server.ui import CARD_URI

logger = logging.getLogger(__name__)

# Outcomes of send_message and reply_to_conversation that need no explaining: a
# confirmed send, and a dry run that verified its target. Every other status,
# a dry run's included, keeps the run's trace. (``invalid_message`` is answered
# before the browser and ``outcome_unknown`` by the frontend proxy, so neither
# reaches the retention call.)
_SEND_SUCCEEDED = frozenset({"sent", "sent_flattened", "confirmation_required"})


def register_messaging_tools(
    mcp: FastMCP, *, tool_timeout: float = DEFAULT_TOOL_TIMEOUT_SECONDS
) -> None:
    """Register all messaging-related tools with the MCP server."""

    # Scrolling to a large limit does not fit the default; a larger configured
    # value wins.
    inbox_timeout = max(tool_timeout, PER_TOOL_TIMEOUT_SECONDS["get_inbox"])

    @mcp.tool(
        timeout=inbox_timeout,
        title="Get Inbox",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"messaging", "scraping"},
        exclude_args=["extractor"],
        app=AppConfig(resource_uri=CARD_URI),
    )
    async def get_inbox(
        ctx: Context,
        limit: Annotated[int, Field(ge=1, le=1000)] = 20,
        extractor: Any | None = None,
    ) -> dict[str, Any]:
        """
        List recent conversations from the LinkedIn messaging inbox.

        Args:
            ctx: FastMCP context for progress reporting
            limit: Maximum number of conversations to load (1-1000, default 20)

        Returns:
            Dict with url, sections (inbox -> raw text), and optional references.
        """
        try:
            extractor = extractor or await get_ready_extractor(
                ctx, tool_name="get_inbox"
            )
            logger.info("Fetching inbox (limit=%d)", limit)

            await ctx.report_progress(
                progress=0, total=100, message="Loading messaging inbox"
            )

            result = await extractor.get_inbox(
                limit=limit, callbacks=MCPContextProgressCallback(ctx)
            )

            await ctx.report_progress(progress=100, total=100, message="Complete")

            return result

        except AuthenticationError as e:
            try:
                await handle_auth_error(e, ctx)
            except Exception as relogin_exc:
                raise_tool_error(relogin_exc, "get_inbox")
        except Exception as e:
            raise_tool_error(e, "get_inbox")  # NoReturn

    @mcp.tool(
        timeout=tool_timeout,
        title="Get Conversation",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"messaging", "scraping"},
        exclude_args=["extractor"],
    )
    async def get_conversation(
        ctx: Context,
        linkedin_username: str | None = None,
        thread_id: str | None = None,
        index: Annotated[int, Field(ge=0)] = 0,
        extractor: Any | None = None,
    ) -> dict[str, Any]:
        """
        Read a specific messaging conversation.

        Provide either linkedin_username or thread_id to identify the conversation.

        Conversation identity and messages are read from LinkedIn's passive
        messaging data responses. The conversation row is never selected, so
        an unread conversation remains unread.

        A conversation is attributed to linkedin_username only through a
        participant's own profile URL in that response, never through whichever
        thread the messaging page happens to have open. A username that matches
        no conversation, or an index past the ones it matches, is refused
        rather than resolved to another thread. Pass a known thread_id to
        bypass username/index resolution.

        Args:
            ctx: FastMCP context for progress reporting
            linkedin_username: LinkedIn username of the conversation participant; a full profile URL is accepted too
            thread_id: LinkedIn messaging thread ID
            index: 0-based selector for which thread to open when the
                participant has multiple threads (e.g. an organic 1-on-1 plus
                an InMail). Ignored when thread_id is provided. To enumerate
                thread IDs first, call search_conversations.

        Returns:
            Dict with url, sections (conversation -> raw text), optional references,
            and an additive conversation object with provider message/participant
            facts and bounded history metadata (exhaustion remains unknown).
        """
        if not linkedin_username and not thread_id:
            raise_tool_error(
                InvalidReferenceError(
                    "Provide at least one of linkedin_username or thread_id"
                ),
                "get_conversation",
            )
        try:
            if thread_id:
                thread_id = normalize_thread_id(thread_id)
            else:
                linkedin_username = normalize_person_identifier(linkedin_username or "")
            extractor = extractor or await get_ready_extractor(
                ctx, tool_name="get_conversation"
            )
            logger.info("Fetching conversation (index=%d)", index)

            await ctx.report_progress(
                progress=0, total=100, message="Loading conversation"
            )

            result = await extractor.get_conversation(
                linkedin_username=linkedin_username,
                thread_id=thread_id,
                index=index,
            )

            await ctx.report_progress(progress=100, total=100, message="Complete")

            return result

        except AuthenticationError as e:
            try:
                await handle_auth_error(e, ctx)
            except Exception as relogin_exc:
                raise_tool_error(relogin_exc, "get_conversation")
        except Exception as e:
            raise_tool_error(e, "get_conversation")  # NoReturn

    @mcp.tool(
        timeout=tool_timeout,
        title="Search Conversations",
        annotations={"readOnlyHint": True, "openWorldHint": True},
        tags={"messaging", "search"},
        exclude_args=["extractor"],
        app=AppConfig(resource_uri=CARD_URI),
    )
    async def search_conversations(
        keywords: Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1)
        ],
        ctx: Context,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
        extractor: Any | None = None,
    ) -> dict[str, Any]:
        """
        Search messages by keyword.

        Args:
            keywords: Search keywords to filter conversations
            ctx: FastMCP context for progress reporting
            limit: Maximum number of conversation references (1-50, default 20)

        Returns:
            Dict with url, sections (search_results -> raw text), and optional references.
        """
        if not any(char.isalnum() for char in keywords):
            raise_tool_error(
                InvalidReferenceError(
                    "keywords must contain at least one letter or digit"
                ),
                "search_conversations",
            )
        try:
            extractor = extractor or await get_ready_extractor(
                ctx, tool_name="search_conversations"
            )
            logger.info("Searching conversations (limit=%d)", limit)

            await ctx.report_progress(
                progress=0, total=100, message="Searching messages"
            )

            result = await extractor.search_conversations(keywords, limit=limit)

            await ctx.report_progress(progress=100, total=100, message="Complete")

            return result

        except AuthenticationError as e:
            try:
                await handle_auth_error(e, ctx)
            except Exception as relogin_exc:
                raise_tool_error(relogin_exc, "search_conversations")
        except Exception as e:
            raise_tool_error(e, "search_conversations")  # NoReturn

    @mcp.tool(
        timeout=tool_timeout,
        title="Send Message",
        annotations={"destructiveHint": True, "openWorldHint": True},
        tags={"messaging", "actions"},
        exclude_args=["extractor"],
    )
    async def send_message(
        linkedin_username: str,
        message: str,
        confirm_send: bool,
        ctx: Context,
        profile_urn: str | None = None,
        extractor: Any | None = None,
    ) -> dict[str, Any]:
        """
        Compose and send a new message to a LinkedIn user.

        Profile-based targeting opens LinkedIn's compose flow. It is not a safe
        reply path for an existing recruiter/InMail or messaging thread: it may
        create a separate DM even after you inspect that thread with
        get_conversation or search_conversations. To answer an existing thread,
        including an InMail from someone who is not a connection, use
        reply_to_conversation with the thread's id instead.

        The recipient must be directly messageable from the profile page. If
        LinkedIn does not expose a normal Message action, use connect_with_person
        first, then retry send_message only after the connection request is
        accepted. Recipient authorization comes from validating one
        recipient-specific Message action carrying the target URN, then following
        its browser navigation and pinning the exact final route. Visible profile
        links or recipient URNs in the composer are optional corroboration; any
        contradiction fails closed. No Voyager or other private API is used. This
        is a write operation when confirm_send is True.

        ``thread_id`` is present only on ``sent`` and ``sent_flattened``: the conversation the
        confirmed message was observed in, or null when the page stayed on
        the compose route. ``retry_safe`` stays the authority for whether a
        retry is safe.

        Args:
            linkedin_username: LinkedIn username of the recipient; a full profile URL or a profile id (ACo..., or an ACw... Sales Navigator lead id) is accepted too, and the recipient is the member that profile page opens
            message: Message text to send. Line breaks (LF or CRLF) are
                supported and typed as Shift+Enter; three or more in a row
                collapse to one blank line. Other C0 control characters
                (including tab and a lone CR) and DEL are rejected.
            confirm_send: Must be True to send the message
            ctx: FastMCP context for progress reporting
            profile_urn: Optional profile URN (e.g. ACoAAB...) to verify against
                the URN exposed by the loaded profile before opening its Message
                action. It never bypasses recipient verification. Obtain via
                get_person_profile. Note: inbox may not always show all messages;
                use search_conversations as a fallback.

        Returns:
            Dict with url, status, message, recipient_selected, sent, and
            retry_safe. ``thread_id`` is present only on ``sent`` and ``sent_flattened``. ``sent``
            is true only after the thread shows the submitted
            text under a new server message ID (or its DOM node gains a
            different event ID); this does not claim delivery or read status.
            It is false both where nothing was submitted and
            where the outcome is unknown. ``retry_safe`` separates the two: it
            is false from the moment a submission is attempted, and calling
            again while it is
            false can deliver the message twice. A ``status`` of
            ``outcome_unknown`` is that same warning from the transport rather
            than the page: the browser process went away with the call in
            flight, so ``sent`` is absent instead of false and only LinkedIn
            itself can say whether the message left. A ``status`` of
            ``sent_flattened`` means the message was delivered (``sent`` is
            true, ``retry_safe`` is false) but LinkedIn dropped its line
            breaks; do not send it again. A ``status`` of
            ``enter_to_send_enabled`` (also on a dry run) means the composer
            showed no Send button, most likely because LinkedIn's Press Enter
            to Send setting is on; nothing was typed, and the setting has to
            be turned off in LinkedIn messaging to send.
        """
        try:
            # Answered before a session is acquired. Caller-owned message
            # validation needs no browser, and acquiring one can spend a login
            # attempt and come back as an authentication error instead of the
            # refusal the caller can act on. Inside the `try` because building
            # the refusal normalizes the recipient, and an unusable one raises
            # `InvalidReferenceError`; outside, that error would skip
            # `raise_tool_error` and reach the caller masked by
            # `mask_error_details` instead of naming the correction.
            refusal = refuse_an_invalid_message(linkedin_username, message)
            if refusal is not None:
                return refusal
            # Also before the browser, and only for a real send: a dry run
            # submits nothing and owes nothing.
            if confirm_send:
                refuse_action(JobStore(), MESSAGES, datetime.now().astimezone())
            linkedin_username = normalize_person_identifier(linkedin_username)
            if profile_urn is not None:
                profile_urn = normalize_profile_urn(profile_urn)
            extractor = extractor or await get_ready_extractor(
                ctx, tool_name="send_message"
            )
            logger.info(
                "Sending message to %s (confirm_send=%s)",
                linkedin_username,
                confirm_send,
            )

            await ctx.report_progress(progress=0, total=100, message="Sending message")

            # The deadline the send budgets against. FastMCP's `fail_after()`
            # starts only once the scraper lock lets the call through, but a
            # daemon frontend gives up `tool_timeout` plus a 30 s margin after
            # it forwarded the call, and the queue and the write gap before
            # the lock can outlast that margin. Counted from arrival, the send
            # answers before either deadline instead of after the frontend's.
            arrived = request_arrived_at.get()
            with anyio.fail_after(
                None if arrived is None else arrived + tool_timeout - time.monotonic()
            ):
                result = await extractor.send_message(
                    linkedin_username,
                    message,
                    confirm_send=confirm_send,
                    profile_urn=profile_urn,
                )
                # `retry_safe` is false from the moment a submission is
                # attempted, which is exactly when a message exists or may: an
                # unconfirmed send is counted because a repeat can deliver it
                # twice.
                if result.get("sent") or result.get("retry_safe") is False:
                    record_action(JobStore(), MESSAGES, datetime.now().astimezone())
                retain_trace_for_failed_action(
                    "send_message", result.get("status"), succeeded=_SEND_SUCCEEDED
                )

                try:
                    # The send has already answered, and this notification is
                    # the last await before the deadline. Landing there would
                    # discard a result that may say the send was confirmed, so
                    # a notification that stalls gives up first. Once the
                    # deadline has already passed, as a stalled event loop can
                    # leave it, any await would hand its cancellation the
                    # result, so the notification is skipped.
                    if anyio.current_time() < anyio.current_effective_deadline():
                        with before_the_reply_deadline():
                            await ctx.report_progress(
                                progress=100, total=100, message="Complete"
                            )
                except BaseException:
                    # Cancellation from outside, such as a client that cancels,
                    # which nothing can answer, so the log line is all that is
                    # left. Quiet where the result says a retry is safe,
                    # because then there is nothing to warn about.
                    if result.get("retry_safe") is False:
                        logger.warning(SEND_INTERRUPTED_WARNING)
                    raise

            return result

        except AuthenticationError as e:
            try:
                await handle_auth_error(e, ctx)
            except Exception as relogin_exc:
                raise_tool_error(relogin_exc, "send_message")
        except Exception as e:
            raise_tool_error(e, "send_message")  # NoReturn

    @mcp.tool(
        timeout=tool_timeout,
        title="Reply to Conversation",
        annotations={"destructiveHint": True, "openWorldHint": True},
        tags={"messaging", "actions"},
        exclude_args=["extractor"],
    )
    async def reply_to_conversation(
        thread_id: str,
        message: str,
        confirm_send: bool,
        ctx: Context,
        extractor: Any | None = None,
    ) -> dict[str, Any]:
        """
        Reply inside an existing LinkedIn messaging thread, InMail included.

        Opens /messaging/thread/<thread_id>/ and types into that thread's own
        reply composer, so the message lands in the same conversation. This is
        the path for answering a recruiter InMail, whose sender may have no
        Message action on their profile. Get the thread_id from get_inbox,
        search_conversations or get_conversation.

        The thread is verified before anything is typed: the page must land on
        exactly the requested thread and stay there, and the composer must be
        the page's one visible editor, inside the thread's main region, with
        one submit button in its own form. Any doubt fails closed. Quick-reply
        buttons an InMail shows are never clicked; a thread that offers only
        those has no composer and returns composer_unavailable. A draft
        already in the composer is left untouched and returns
        composer_occupied. No Voyager or other private API is used. This is a
        write operation when confirm_send is True.

        Args:
            thread_id: LinkedIn messaging thread ID, or a /messaging/thread/<id>/
                reference as another tool returned it
            message: Message text to send, read as send_message reads it. Line
                breaks (LF or CRLF) are typed as Shift+Enter; three or more in a
                row collapse to one blank line. Other C0 control characters
                (including tab and a lone CR) and DEL are rejected.
            confirm_send: Must be True to send. False is a dry run that verifies
                the thread and composer, types nothing, and says who the reply
                would go to.
            ctx: FastMCP context for progress reporting

        Returns:
            Dict with url, status, message, recipient_selected, sent, retry_safe,
            thread_id and participant. ``participant`` is the name shown in the
            thread's title, or null where it could not be read; it is reported,
            never used to decide anything. ``sent`` and ``retry_safe`` mean what
            they mean for send_message, including the ``sent_flattened`` status:
            calling again while ``retry_safe`` is false can deliver the
            message twice. A ``status`` of
            ``outcome_unknown`` means the browser went away mid-call and only
            LinkedIn can say whether the message left. ``enter_to_send_enabled``,
            also returned on a dry run, means what it means for send_message.
        """
        try:
            # Answered before a session is acquired, as in send_message, and
            # inside the `try` for the same reason: an unusable thread id
            # raises `InvalidReferenceError`, which has to name the correction.
            refusal = refuse_an_invalid_reply(thread_id, message)
            if refusal is not None:
                return refusal
            # A dry run submits nothing and owes nothing. A reply shares the
            # messages cap with send_message: it is the same act on the account.
            if confirm_send:
                refuse_action(JobStore(), MESSAGES, datetime.now().astimezone())
            thread_id = normalize_thread_id(thread_id)
            extractor = extractor or await get_ready_extractor(
                ctx, tool_name="reply_to_conversation"
            )
            logger.info(
                "Replying in thread %s (confirm_send=%s)", thread_id, confirm_send
            )

            await ctx.report_progress(progress=0, total=100, message="Sending reply")

            # Budgeted from arrival, as send_message is.
            arrived = request_arrived_at.get()
            with anyio.fail_after(
                None if arrived is None else arrived + tool_timeout - time.monotonic()
            ):
                result = await extractor.reply_to_conversation(
                    thread_id,
                    message,
                    confirm_send=confirm_send,
                )
                if result.get("sent") or result.get("retry_safe") is False:
                    record_action(JobStore(), MESSAGES, datetime.now().astimezone())
                retain_trace_for_failed_action(
                    "reply_to_conversation",
                    result.get("status"),
                    succeeded=_SEND_SUCCEEDED,
                )

                try:
                    # As send_message: no await once the deadline has passed.
                    if anyio.current_time() < anyio.current_effective_deadline():
                        with before_the_reply_deadline():
                            await ctx.report_progress(
                                progress=100, total=100, message="Complete"
                            )
                except BaseException:
                    if result.get("retry_safe") is False:
                        logger.warning(SEND_INTERRUPTED_WARNING)
                    raise

            return result

        except AuthenticationError as e:
            try:
                await handle_auth_error(e, ctx)
            except Exception as relogin_exc:
                raise_tool_error(relogin_exc, "reply_to_conversation")
        except Exception as e:
            raise_tool_error(e, "reply_to_conversation")  # NoReturn
