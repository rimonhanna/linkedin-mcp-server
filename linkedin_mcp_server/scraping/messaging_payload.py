"""Locale-independent parsing for LinkedIn's passive messaging payloads."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, Literal, NotRequired, TypedDict
from urllib.parse import quote, unquote, urlparse

import re

from linkedin_mcp_server.scraping.identifiers import (
    normalize_person_identifier,
    normalize_thread_id,
)
from linkedin_mcp_server.scraping.page_invite_payload import member_id_of
from linkedin_mcp_server.scraping.link_metadata import (
    Reference,
    classify_link,
    dedupe_references,
)

_MESSAGE_CONTAINER_KEYS = (
    "messengerMessagesBySyncToken",
    "messengerMessagesByAnchorTimestamp",
)
_DELIVERED_AT_RE = re.compile(r"(?P<prefix>deliveredAt(?:%3A|:))(?P<value>\d+)")
_COUNT_BEFORE_RE = re.compile(r"countBefore(?:%3A|:)(?P<value>\d+)")


def _mapping(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _nested_mapping(root: Any, *keys: str) -> dict[str, Any] | None:
    current = _mapping(root)
    for key in keys:
        if current is None:
            return None
        current = _mapping(current.get(key))
    return current


def _elements(container: dict[str, Any] | None) -> list[dict[str, Any]]:
    values = container.get("elements") if container is not None else None
    if not isinstance(values, list):
        return []
    return [value for value in values if isinstance(value, dict)]


def conversation_container(payload: Any) -> dict[str, Any] | None:
    """Return the messengerConversationsBy* container, whichever query made it."""
    data = _nested_mapping(payload, "data")
    if data is None:
        return None
    for key, value in data.items():
        if key.startswith("messengerConversationsBy") and isinstance(value, dict):
            return value
    return None


def conversation_elements(payload: Any) -> list[dict[str, Any]]:
    """Return conversation entities from a messengerConversations response."""
    return _elements(conversation_container(payload))


def message_elements(payload: Any) -> list[dict[str, Any]]:
    """Return message entities from a passive messengerMessages response."""
    data = _nested_mapping(payload, "data")
    if data is None:
        return []
    for key in _MESSAGE_CONTAINER_KEYS:
        container = _mapping(data.get(key))
        if container is not None:
            return _elements(container)
    return []


def _rich_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    mapping = _mapping(value)
    if mapping is None:
        return ""
    text = mapping.get("text")
    if isinstance(text, str):
        return text.strip()
    for child in mapping.values():
        nested = _rich_text(child)
        if nested:
            return nested
    return ""


def conversation_thread_path(item: dict[str, Any]) -> str | None:
    raw_url = item.get("conversationUrl")
    if not isinstance(raw_url, str):
        return None
    parsed = urlparse(raw_url)
    path = parsed.path
    prefix = "/messaging/thread/"
    if not path.startswith(prefix):
        return None
    remainder = path[len(prefix) :].strip("/")
    if not remainder or "/" in remainder:
        return None
    try:
        thread_id = normalize_thread_id(remainder)
    except Exception:
        return None
    return f"/messaging/thread/{thread_id}/"


def _conversation_title(item: dict[str, Any]) -> str:
    return _rich_text(item.get("title"))


def build_conversation_references(
    payloads: Iterable[Any], *, limit: int | None, context: str
) -> list[Reference]:
    """Build stable thread references without selecting conversation rows."""
    references: list[Reference] = []
    seen: set[str] = set()
    for payload in payloads:
        for item in conversation_elements(payload):
            path = conversation_thread_path(item)
            if path is None or path in seen:
                continue
            seen.add(path)
            reference: Reference = {
                "kind": "conversation",
                "url": path,
                "context": context,
            }
            last_activity = provider_timestamp(item.get("lastActivityAt"))
            if last_activity is not None:
                reference["last_activity_at"] = last_activity
            if isinstance(item.get("read"), bool):
                reference["read"] = item["read"]
            title = _conversation_title(item)
            if title:
                reference["text"] = title
            references.append(reference)
            if limit is not None and len(references) >= limit:
                return references
    return references


# get_conversation returns the full text; this keeps a 1000-row inbox usable.
_PREVIEW_MAX_CHARS = 500


def _last_message_preview(item: dict[str, Any]) -> str:
    for key in ("latestMessage", "lastMessage", "messages"):
        value = item.get(key)
        container = _mapping(value)
        elements = _elements(container) if container is not None else []
        message = elements[0] if elements else container
        text = _rich_text(message.get("body")) if message is not None else ""
        if text:
            if len(text) > _PREVIEW_MAX_CHARS:
                return text[:_PREVIEW_MAX_CHARS].rstrip() + "..."
            return text
    return ""


def _is_unread(item: dict[str, Any]) -> bool:
    return item.get("read") is False


def conversation_rows_text(payloads: Iterable[Any], paths: set[str]) -> str:
    """Render the result rows (names, date, unread marker, last message) from the payload alone.

    Every row ends with its thread path, so a payload that holds conversations
    never renders as empty text and a row can be followed up.
    """
    rows: list[str] = []
    seen: set[str] = set()
    for payload in payloads:
        for item in conversation_elements(payload):
            path = conversation_thread_path(item)
            if path is None or path not in paths or path in seen:
                continue
            seen.add(path)
            participants = item.get("conversationParticipants")
            names = (
                [
                    name
                    for participant in participants
                    if (name := _participant_name(participant))
                ]
                if isinstance(participants, list)
                else []
            )
            lines = [
                _conversation_title(item) or ", ".join(names),
                provider_timestamp(item.get("lastActivityAt")) or "",
                "Unread" if _is_unread(item) else "",
                _last_message_preview(item),
            ]
            rows.append("\n".join(line for line in (*lines, path) if line))
    return "\n\n".join(rows)


def _member_profile_urls(item: dict[str, Any]) -> Iterable[str]:
    participants = item.get("conversationParticipants")
    if not isinstance(participants, list):
        return
    for participant in participants:
        member = _nested_mapping(participant, "participantType", "member")
        profile_url = member.get("profileUrl") if member is not None else None
        if isinstance(profile_url, str):
            yield profile_url


def conversation_matches_username(item: dict[str, Any], username: str) -> bool:
    """Match a conversation through a participant's stable profile URL."""
    try:
        expected = normalize_person_identifier(username).casefold()
    except Exception:
        return False
    for profile_url in _member_profile_urls(item):
        try:
            actual = normalize_person_identifier(profile_url).casefold()
        except Exception:
            continue
        if actual == expected:
            return True
    return False


def find_conversation_by_thread_id(
    conversations: Iterable[dict[str, Any]], thread_id: str
) -> dict[str, Any] | None:
    """Return only the conversation whose URL carries the exact thread ID."""
    expected = f"/messaging/thread/{normalize_thread_id(thread_id)}/"
    return next(
        (item for item in conversations if conversation_thread_path(item) == expected),
        None,
    )


def replace_conversation_urn(
    request_url: str, source_urn: str, target_urn: str
) -> str | None:
    """Replace exactly one encoded or raw URN while preserving query syntax."""
    encoded_source = quote(source_urn, safe="")
    encoded_target = quote(target_urn, safe="")
    if request_url.count(encoded_source) == 1:
        return request_url.replace(encoded_source, encoded_target, 1)
    if request_url.count(source_urn) == 1:
        return request_url.replace(source_urn, target_urn, 1)
    return None


def build_message_page_url(
    request_url: str,
    conversation_urn: str,
    *,
    delivered_at: int,
    count_before: int = 20,
) -> str | None:
    """Retarget a captured message query to one bounded older-history page."""
    if not conversation_urn or delivered_at < 0 or count_before < 1:
        return None
    encoded_urn = quote(conversation_urn, safe="")
    identity_count = request_url.count(encoded_urn) + request_url.count(
        conversation_urn
    )
    anchors = list(_DELIVERED_AT_RE.finditer(request_url))
    counts = list(_COUNT_BEFORE_RE.finditer(request_url))
    if (
        identity_count != 1
        or len(anchors) != 1
        or len(counts) != 1
        or int(counts[0].group("value")) != count_before
    ):
        return None
    return _DELIVERED_AT_RE.sub(
        lambda match: f"{match.group('prefix')}{delivered_at}", request_url, count=1
    )


def _message_identity(item: dict[str, Any]) -> tuple[Any, ...] | None:
    for key in ("entityUrn", "backendUrn", "messageUrn"):
        value = item.get(key)
        if isinstance(value, str) and value:
            return (key, value)
    return None


def merge_message_elements(
    pages: Iterable[Iterable[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Merge overlapping history pages and retain chronological order."""
    unique: dict[tuple[Any, ...], dict[str, Any]] = {}
    for page in pages:
        for item in page:
            identity = _message_identity(item)
            # Equal text and delivery time do not prove equal message identity.
            unique.setdefault(
                identity if identity is not None else ("unknown", len(unique)), item
            )
    return sorted(
        unique.values(),
        key=lambda item: (
            item.get("deliveredAt")
            if isinstance(item.get("deliveredAt"), int)
            else 2**63 - 1
        ),
    )


def _walk_mappings(value: Any) -> Iterable[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_mappings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_mappings(child)


def build_message_references(
    elements: Iterable[dict[str, Any]],
    *,
    conversation: dict[str, Any] | None = None,
) -> list[Reference]:
    """Extract participant and attachment links from verified message data."""
    references: list[Reference] = []
    if conversation is not None:
        participants = conversation.get("conversationParticipants")
        if isinstance(participants, list):
            for participant in participants:
                member = _nested_mapping(participant, "participantType", "member")
                if member is None:
                    continue
                profile_url = member.get("profileUrl")
                if not isinstance(profile_url, str):
                    continue
                classified = classify_link(profile_url)
                if classified is None or classified[0] != "person":
                    continue
                name = " ".join(
                    part
                    for key in ("firstName", "lastName")
                    if (part := _rich_text(member.get(key)))
                )
                reference: Reference = {
                    "kind": "person",
                    "url": classified[1],
                    "context": "conversation",
                }
                if name:
                    reference["text"] = name
                references.append(reference)
    for item in elements:
        mappings = list(_walk_mappings(item))
        for mapping in mappings:
            profile_url = mapping.get("profileUrl")
            if not isinstance(profile_url, str):
                continue
            classified = classify_link(profile_url)
            if classified is None:
                continue
            kind, url = classified
            if conversation is not None and kind == "person":
                continue
            reference: Reference = {
                "kind": kind,
                "url": url,
                "context": "conversation",
            }
            name = " ".join(
                part
                for part in (
                    _rich_text(mapping.get("firstName")),
                    _rich_text(mapping.get("lastName")),
                )
                if part
            )
            if name:
                reference["text"] = name
            references.append(reference)

        for mapping in mappings:
            for value in mapping.values():
                if not isinstance(value, str) or not value.startswith(
                    ("http://", "https://")
                ):
                    continue
                classified = classify_link(value)
                if classified is None:
                    continue
                kind, url = classified
                if conversation is not None and kind == "person":
                    continue
                references.append({"kind": kind, "url": url, "context": "conversation"})
    return dedupe_references(references, cap=12)


def _participant_name(participant: Any) -> str:
    member = _nested_mapping(participant, "participantType", "member")
    if member is None:
        return ""
    parts = (_rich_text(member.get("firstName")), _rich_text(member.get("lastName")))
    return " ".join(part for part in parts if part)


def format_message_elements(
    elements: Iterable[dict[str, Any]], *, timezone: tzinfo | None = None
) -> str:
    """Render provider messages chronologically, optionally in the legacy shape."""
    indexed = list(enumerate(elements))

    def order(entry: tuple[int, dict[str, Any]]) -> tuple[int, int]:
        index, item = entry
        delivered_at = item.get("deliveredAt")
        return (
            delivered_at if isinstance(delivered_at, int) else 2**63 - 1,
            index,
        )

    blocks: list[str] = []
    rendered_date = None
    for _, item in sorted(indexed, key=order):
        body = next(
            (
                text
                for key in ("body", "renderContentFallbackText", "subject", "footer")
                if (text := _rich_text(item.get(key)))
            ),
            "",
        )
        if not body:
            continue
        sender = _participant_name(item.get("sender"))
        delivered_at = item.get("deliveredAt")
        when = None
        if timezone is not None and isinstance(delivered_at, int):
            try:
                when = datetime.fromtimestamp(delivered_at / 1000, tz=timezone)
            except (OSError, OverflowError, ValueError):
                pass
        if when is None or not sender:
            blocks.append(f"{sender}\n{body}" if sender else body)
            continue

        hour = when.hour % 12 or 12
        clock = f"{hour}:{when.minute:02d} {'AM' if when.hour < 12 else 'PM'}"
        lines: list[str] = []
        if when.date() != rendered_date:
            lines.append(f"{when:%b} {when.day}, {when.year}")
            rendered_date = when.date()
        lines.extend(
            (
                f"{sender} sent the following message at {clock}",
                f"View {sender}'s profile",
                f"{sender} {clock}",
                body,
            )
        )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


class MessagingParticipant(TypedDict, total=False):
    """Facts from a conversation participant or message sender, never links in bodies."""

    name: str
    profileUrl: str
    providerIdentity: str


class StructuredMessage(TypedDict, total=False):
    """Provider message facts; missing facts remain absent."""

    id: str
    sentAt: str
    body: str
    # What LinkedIn shows for a message without a body (a shared post, say).
    fallbackText: str
    subject: str
    sender: MessagingParticipant


HistoryStopReason = Literal[
    "short_batch",
    "empty_batch",
    "history_template_unavailable",
    "no_timestamp",
    "no_progress",
    "page_limit",
]


class MessageHistory(TypedDict):
    """Observed acquisition bounds, without a provider completeness claim."""

    scope: Literal["bounded_thread"]
    exhaustion: Literal["unknown"]
    stopReason: HistoryStopReason
    pagesFetched: int
    messageCount: int
    pageSize: int
    maxOlderPages: int


class ParticipantCoverage(TypedDict):
    """Resolution of captured participant records, not inbox population coverage."""

    status: Literal["resolved", "partial", "unavailable"]
    sourceCount: NotRequired[int]
    unresolvedCount: NotRequired[int]


class StructuredConversation(TypedDict):
    """Additive machine-readable supplement to the rendered conversation section."""

    id: NotRequired[str]
    participants: list[MessagingParticipant]
    participantCoverage: ParticipantCoverage
    messages: list[StructuredMessage]
    timestampSource: Literal["deliveredAt_unix_ms"]
    history: MessageHistory


def provider_timestamp(value: Any) -> str | None:
    """Convert a provider Unix-millisecond instant without local timezone inference."""
    if type(value) is not int or value < 0:
        return None
    try:
        instant = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=value)
    except (OverflowError, ValueError):
        return None
    return instant.isoformat(timespec="milliseconds")


def _provider_identity(item: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    return next(
        (
            value
            for key in keys
            if isinstance(value := item.get(key), str) and value.strip()
        ),
        None,
    )


def _structured_participant(value: Any) -> MessagingParticipant:
    participant = _mapping(value)
    if participant is None:
        return {}
    member = _nested_mapping(participant, "participantType", "member")
    if member is None:
        return {}
    result: MessagingParticipant = {}
    name = _participant_name(participant)
    if name:
        result["name"] = name
    profile_url = member.get("profileUrl")
    if isinstance(profile_url, str):
        classified = classify_link(profile_url)
        if classified is not None and classified[0] == "person":
            result["profileUrl"] = classified[1]
    identity = _provider_identity(participant, ("entityUrn", "backendUrn"))
    if identity is not None:
        result["providerIdentity"] = identity
    return result


def build_structured_conversation(
    conversation: dict[str, Any],
    elements: Iterable[dict[str, Any]],
    *,
    history: MessageHistory,
) -> StructuredConversation:
    """Retain verified provider fields discarded by the legacy text renderer."""
    participants = conversation.get("conversationParticipants")
    result: StructuredConversation = {
        "participants": [_structured_participant(item) for item in participants]
        if isinstance(participants, list)
        else [],
        "participantCoverage": {"status": "unavailable"},
        "messages": [],
        "timestampSource": "deliveredAt_unix_ms",
        "history": history.copy(),
    }
    if isinstance(participants, list):
        unresolved = sum(
            not (parsed.get("profileUrl") or parsed.get("providerIdentity"))
            for item in participants
            for parsed in [_structured_participant(item)]
        )
        result["participantCoverage"] = {
            "status": "partial" if unresolved else "resolved",
            "sourceCount": len(participants),
            "unresolvedCount": unresolved,
        }
    path = conversation_thread_path(conversation)
    if path is not None:
        result["id"] = path.removeprefix("/messaging/thread/").removesuffix("/")
    for item in elements:
        message: StructuredMessage = {}
        identity = _provider_identity(item, ("entityUrn", "backendUrn", "messageUrn"))
        if identity is not None:
            message["id"] = identity
        timestamp = provider_timestamp(item.get("deliveredAt"))
        if timestamp is not None:
            message["sentAt"] = timestamp
        body = item.get("body")
        if isinstance(body, dict):
            body = body.get("text")
        if isinstance(body, str) and body.strip():
            message["body"] = body
        elif fallback := next(
            (
                text
                for key in ("renderContentFallbackText", "footer")
                if (text := _rich_text(item.get(key)))
            ),
            "",
        ):
            message["fallbackText"] = fallback
        if subject := _rich_text(item.get("subject")):
            message["subject"] = subject
        sender = _structured_participant(item.get("sender"))
        if sender:
            message["sender"] = sender
        result["messages"].append(message)
    return result


# The signed-in member's mailbox, and a participant's own identity, both name a
# profile as ``urn:li:fsd_profile:<ACoA id>``; a participant's is wrapped in a
# ``urn:li:msg_messagingParticipant:`` URN (measured 2026-12-20).
_FSD_PROFILE_PREFIX = "urn:li:fsd_profile:"
_PROFILE_ID_RE = re.compile(r"AC[A-Za-z0-9_-]{8,78}")
_PARTICIPANT_IDENTITY_KEYS = ("entityUrn", "backendUrn", "hostIdentityUrn")

InboxViewerCheck = Literal["mailbox_names_several", "mailbox_missing"]


class InboxParticipant(TypedDict):
    """A conversation's other member: ids only from the provider's own data."""

    name: str | None
    profileId: str | None
    memberId: int | None


class InboxRow(TypedDict):
    """One conversation row of get_inbox / search_conversations.

    ``participantsUnconfirmed`` is set when the row could not prove by id that
    its participants leave out the signed-in member: a member participant
    without an id was dropped, or no participant was the viewer.
    """

    id: str
    participants: list[InboxParticipant]
    lastActivityAt: str | None
    read: bool | None
    preview: str | None
    participantsUnconfirmed: NotRequired[bool]


def profile_id_from_urn(value: Any) -> str | None:
    """The ``ACoA…`` id a ``urn:li:fsd_profile:`` URN names, nested or not."""
    if not isinstance(value, str):
        return None
    value = unquote(value)
    _, found, rest = value.partition(_FSD_PROFILE_PREFIX)
    if not found:
        return None
    candidate = rest.rstrip(")")
    return candidate if _PROFILE_ID_RE.fullmatch(candidate) else None


def _profile_id_from_url(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    segments = [part for part in urlparse(value).path.split("/") if part]
    if len(segments) != 2 or segments[0] != "in":
        return None
    candidate = unquote(segments[1])
    # A vanity name is not an id; only the ``/in/<ACoA id>/`` form names one.
    return candidate if _PROFILE_ID_RE.fullmatch(candidate) else None


def participant_profile_id(participant: Any) -> str | None:
    """A member participant's profile id, or None when it is absent or disputed."""
    record = _mapping(participant)
    if record is None:
        return None
    member = _nested_mapping(record, "participantType", "member")
    found = {
        profile_id
        for key in _PARTICIPANT_IDENTITY_KEYS
        if (profile_id := profile_id_from_urn(record.get(key))) is not None
    }
    if member is not None:
        if (from_url := _profile_id_from_url(member.get("profileUrl"))) is not None:
            found.add(from_url)
    # Two different ids for one participant is a contradiction, not a choice.
    return next(iter(found)) if len(found) == 1 else None


def member_id_from_profile_id(profile_id: str | None) -> int | None:
    """The numeric member id an ``ACoA``/``ACwA`` id decodes to, offline."""
    if profile_id is None:
        return None
    decoded = member_id_of(profile_id)
    return int(decoded) if decoded is not None else None


def inbox_viewer(
    mailbox_urns: Iterable[str],
) -> tuple[str | None, InboxViewerCheck | None]:
    """The signed-in member's profile id, decided by id and never by name.

    The page names its own mailbox (``mailboxUrn``) in every conversations
    request; that is the answer when it names exactly one profile. Nothing
    else is: without a mailbox the viewer is unknown and the caller withholds
    the rows, because a guess that lands on another member would return the
    signed-in user as a contact.
    """
    mailbox = {
        profile_id
        for urn in mailbox_urns
        if (profile_id := profile_id_from_urn(urn)) is not None
    }
    if len(mailbox) > 1:
        return None, "mailbox_names_several"
    if mailbox:
        return next(iter(mailbox)), None
    return None, "mailbox_missing"


def _inbox_participant(participant: Any) -> InboxParticipant | None:
    if _nested_mapping(participant, "participantType", "member") is None:
        return None
    profile_id = participant_profile_id(participant)
    return {
        "name": _participant_name(participant) or None,
        "profileId": profile_id,
        "memberId": member_id_from_profile_id(profile_id),
    }


def build_inbox_rows(
    payloads: Iterable[Any], paths: list[str], viewer: str
) -> list[InboxRow]:
    """Structured rows for ``paths``, in that order; the viewer is left out by id."""
    by_path: dict[str, dict[str, Any]] = {}
    for payload in payloads:
        for item in conversation_elements(payload):
            path = conversation_thread_path(item)
            if path is not None:
                by_path.setdefault(path, item)
    rows: list[InboxRow] = []
    for path in paths:
        item = by_path.get(path)
        if item is None:
            continue
        raw = item.get("conversationParticipants")
        participants: list[InboxParticipant] = []
        unconfirmed = False
        names_viewer = False
        for participant in raw if isinstance(raw, list) else []:
            parsed = _inbox_participant(participant)
            if parsed is None:
                continue
            if parsed["profileId"] is None:
                # Without an id it may be the signed-in member under any name.
                unconfirmed = True
            elif parsed["profileId"] == viewer:
                names_viewer = True
            else:
                participants.append(parsed)
        read = item.get("read")
        row: InboxRow = {
            "id": path.removeprefix("/messaging/thread/").removesuffix("/"),
            "participants": participants,
            "lastActivityAt": provider_timestamp(item.get("lastActivityAt")),
            "read": read if isinstance(read, bool) else None,
            "preview": _last_message_preview(item) or None,
        }
        if unconfirmed or not names_viewer:
            row["participantsUnconfirmed"] = True
        rows.append(row)
    return rows
