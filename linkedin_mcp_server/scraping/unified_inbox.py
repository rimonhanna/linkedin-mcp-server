"""Merge LinkedIn and Sales Navigator inboxes, and one person's threads.

Pure: takes the reads' results (or the error each raised) and never touches a
page. A person is the same across the two inboxes only when the numeric member
id says so; a name never joins two threads, because two members can share one
and one member can be shown under two.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, NotRequired, TypedDict

from linkedin_mcp_server.exceptions import AccountCooldownError, ActionLimitError
from linkedin_mcp_server.scraping.contracts import limit_exceeded_section_error
from linkedin_mcp_server.scraping.messaging_payload import (
    member_id_from_profile_id,
    participant_profile_id,
)

Source = Literal["linkedin", "sales_navigator"]
SOURCES: tuple[Source, ...] = ("linkedin", "sales_navigator")


class UnifiedParticipant(TypedDict):
    name: str | None
    memberId: int | None
    profileId: NotRequired[str | None]
    leadId: NotRequired[str]


class UnifiedRow(TypedDict):
    source: Source
    id: str
    participants: list[UnifiedParticipant]
    lastActivityAt: str | None
    unread: bool | None
    preview: str | None
    participantsUnconfirmed: NotRequired[bool]


class UnifiedThread(TypedDict):
    source: Source
    id: str
    lastActivityAt: str | None
    unread: bool | None
    preview: str | None


class UnifiedConversation(TypedDict):
    """One person's threads, or one thread that could not be joined by id.

    The row's own time, unread and preview describe all its ``threads``, which
    are newest first.
    """

    sources: list[Source]
    threads: list[UnifiedThread]
    participants: list[UnifiedParticipant]
    lastActivityAt: str | None
    unread: bool | None
    preview: str | None
    participantsUnconfirmed: NotRequired[bool]


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _member_id(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def linkedin_rows(result: dict[str, Any]) -> list[UnifiedRow]:
    """get_inbox's ``conversations`` as unified rows."""
    rows: list[UnifiedRow] = []
    for item in result.get("conversations") or []:
        if not isinstance(item, dict) or _str(item.get("id")) is None:
            continue
        read = item.get("read")
        row: UnifiedRow = {
            "source": "linkedin",
            "id": item["id"],
            "participants": [
                {
                    "name": _str(person.get("name")),
                    "memberId": _member_id(person.get("memberId")),
                    "profileId": _str(person.get("profileId")),
                }
                for person in item.get("participants") or []
                if isinstance(person, dict)
            ],
            "lastActivityAt": _str(item.get("lastActivityAt")),
            "unread": (not read) if isinstance(read, bool) else None,
            "preview": _str(item.get("preview")),
        }
        if item.get("participantsUnconfirmed") is True:
            row["participantsUnconfirmed"] = True
        rows.append(row)
    return rows


def sales_navigator_rows(result: dict[str, Any]) -> list[UnifiedRow]:
    """get_sales_navigator_inbox's ``conversations`` as unified rows."""
    rows: list[UnifiedRow] = []
    for item in result.get("conversations") or []:
        if not isinstance(item, dict) or _str(item.get("id")) is None:
            continue
        unread = item.get("unread")
        participants: list[UnifiedParticipant] = []
        for person in item.get("participants") or []:
            if not isinstance(person, dict) or _str(person.get("leadId")) is None:
                continue
            participants.append(
                {
                    "name": _str(person.get("name")),
                    "memberId": _member_id(person.get("memberId")),
                    "leadId": person["leadId"],
                }
            )
        rows.append(
            {
                "source": "sales_navigator",
                "id": item["id"],
                "participants": participants,
                "lastActivityAt": _str(item.get("lastMessageAt")),
                "unread": unread if isinstance(unread, bool) else None,
                "preview": _str(item.get("lastMessagePreview")),
            }
        )
    return rows


def _instant(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def merge_rows(*sources: list[UnifiedRow]) -> list[UnifiedRow]:
    """Newest first by instant; a row without a readable time goes last.

    Sorted on the parsed instant, not the string: the two inboxes write their
    timestamps in different ISO forms. Ties keep each source's own order.
    """
    rows = [row for source in sources for row in source]
    return sorted(
        rows,
        key=lambda row: (
            (instant := _instant(row["lastActivityAt"])) is None,
            -(instant or 0.0),
        ),
    )


def _only_member(row: UnifiedRow) -> int | None:
    """The member a one-to-one thread is with; None for anything else.

    An unconfirmed row may be a group whose other member was dropped, so it is
    never taken for a one-to-one thread.
    """
    if row.get("participantsUnconfirmed") or len(row["participants"]) != 1:
        return None
    return row["participants"][0]["memberId"]


def _any_unread(values: list[bool | None]) -> bool | None:
    if True in values:
        return True
    return None if None in values else False


def join_people(rows: list[UnifiedRow]) -> list[UnifiedConversation]:
    """One conversation per person, in the order the merged rows first name them.

    Every one-to-one thread with an equal ``memberId`` joins, whichever inbox
    it is in. Group threads and people without a member id stay on their own.
    """
    joined: list[UnifiedConversation] = []
    by_member: dict[int, UnifiedConversation] = {}
    for row in rows:
        thread: UnifiedThread = {
            "source": row["source"],
            "id": row["id"],
            "lastActivityAt": row["lastActivityAt"],
            "unread": row["unread"],
            "preview": row["preview"],
        }
        member_id = _only_member(row)
        known = by_member.get(member_id) if member_id is not None else None
        if known is None:
            conversation: UnifiedConversation = {
                "sources": [row["source"]],
                "threads": [thread],
                "participants": row["participants"],
                "lastActivityAt": row["lastActivityAt"],
                "unread": row["unread"],
                "preview": row["preview"],
            }
            if row.get("participantsUnconfirmed"):
                conversation["participantsUnconfirmed"] = True
            joined.append(conversation)
            if member_id is not None:
                by_member[member_id] = conversation
            continue
        known["threads"].append(thread)
        if row["source"] not in known["sources"]:
            known["sources"].append(row["source"])
        known["unread"] = _any_unread([item["unread"] for item in known["threads"]])
        # The two inboxes name one member by different ids; keep both.
        person, other = known["participants"][0], row["participants"][0]
        merged: UnifiedParticipant = {**other, **person}
        merged["name"] = person["name"] or other["name"]
        known["participants"] = [merged]
    return joined


def source_error(error: Exception) -> dict[str, Any]:
    """The ``section_errors`` entry for a source whose read raised."""
    if isinstance(error, ActionLimitError):
        return limit_exceeded_section_error(error)
    if isinstance(error, AccountCooldownError):
        return {
            "error_type": error.error_type,
            "error_message": str(error),
            "resume_at": error.resume_at,
        }
    return {"error_type": type(error).__name__, "error_message": str(error)}


def build_unified_inbox(
    results: dict[Source, dict[str, Any] | Exception],
) -> dict[str, Any]:
    """The unified result from each source's result or the error it raised."""
    per_source: dict[Source, list[UnifiedRow]] = {}
    section_errors: dict[str, Any] = {}
    marked_read = False
    for source in SOURCES:
        outcome = results.get(source)
        if outcome is None:
            continue
        if isinstance(outcome, Exception):
            section_errors[source] = source_error(outcome)
            continue
        reader = linkedin_rows if source == "linkedin" else sales_navigator_rows
        per_source[source] = reader(outcome)
        marked_read = marked_read or outcome.get("marked_read") is True
        for name, entry in (outcome.get("section_errors") or {}).items():
            section_errors[f"{source}.{name}"] = entry
    conversations = join_people(merge_rows(*per_source.values()))
    result: dict[str, Any] = {
        "url": "https://www.linkedin.com/messaging/",
        "sections": {},
        "conversations": conversations,
    }
    if marked_read:
        result["marked_read"] = True
    if text := render_rows(conversations):
        result["sections"]["inbox"] = text
    if section_errors:
        result["section_errors"] = section_errors
    return result


def render_rows(rows: list[UnifiedConversation]) -> str:
    """One line per conversation, for clients that read only the text."""
    lines: list[str] = []
    for row in rows:
        names = ", ".join(p["name"] or "?" for p in row["participants"]) or "?"
        parts = [
            "+".join(row["sources"]),
            names,
            row["lastActivityAt"] or "",
            "unread" if row["unread"] else "",
            row["preview"] or "",
            " ".join(f"{t['source']}:{t['id']}" for t in row["threads"]),
        ]
        lines.append(" | ".join(part for part in parts if part))
    return "\n".join(lines)


class ThreadRef(TypedDict):
    source: Source
    id: str


class UnifiedMessage(TypedDict):
    source: Source
    id: str | None
    sentAt: str | None
    # None when the message names no sender by id.
    fromViewer: bool | None
    senderName: str | None
    body: str
    subject: NotRequired[str]
    inmail: NotRequired[bool]


def _linkedin_member(participant: Any) -> int | None:
    """The member a get_conversation participant or sender names by id."""
    if not isinstance(participant, dict):
        return None
    return member_id_from_profile_id(
        participant_profile_id(
            {
                "entityUrn": participant.get("providerIdentity"),
                "participantType": {
                    "member": {"profileUrl": participant.get("profileUrl")}
                },
            }
        )
    )


def _is_one_to_one(source: Source, thread: dict[str, Any], member_id: int) -> bool:
    people = [p for p in thread.get("participants") or [] if isinstance(p, dict)]
    if source == "sales_navigator":
        # Sales Navigator already left the signed-in member out.
        return [_member_id(p.get("memberId")) for p in people] == [member_id]
    return (
        len(people) == 2 and [_linkedin_member(p) for p in people].count(member_id) == 1
    )


def _thread_messages(
    source: Source, thread: dict[str, Any], member_id: int
) -> list[UnifiedMessage]:
    messages: list[UnifiedMessage] = []
    for item in thread.get("messages") or []:
        if not isinstance(item, dict):
            continue
        if source == "linkedin":
            sender = item.get("sender")
            sender_id = _linkedin_member(sender)
            # The thread is one-to-one, so any other member is the viewer.
            from_viewer = None if sender_id is None else sender_id != member_id
            name = _str(sender.get("name")) if isinstance(sender, dict) else None
        else:
            from_viewer = item.get("fromViewer") is True
            if not from_viewer and _str(item.get("senderLeadId")) is None:
                from_viewer = None
            name = _str(item.get("senderName"))
        message: UnifiedMessage = {
            "source": source,
            "id": _str(item.get("id")),
            "sentAt": _str(item.get("sentAt")),
            "fromViewer": from_viewer,
            "senderName": name,
            "body": _str(item.get("body")) or _str(item.get("fallbackText")) or "",
        }
        if (subject := _str(item.get("subject"))) is not None:
            message["subject"] = subject
        if item.get("inmail") is True:
            message["inmail"] = True
        messages.append(message)
    return messages


def interleave(threads: list[list[UnifiedMessage]]) -> list[UnifiedMessage]:
    """Oldest first; a message both inboxes hold is kept once.

    The two inboxes write ids differently, so the same message is recognised by
    its text and its second. Only across inboxes: one inbox repeating a text is
    two messages. An undated message keeps its place after the one before it.
    """
    dated: list[tuple[float, UnifiedMessage]] = []
    for messages in threads:
        previous = float("-inf")
        for message in messages:
            instant = _instant(message["sentAt"])
            previous = previous if instant is None else instant
            dated.append((previous, message))
    result: list[UnifiedMessage] = []
    seen: dict[tuple[int, str], Source] = {}
    for _, message in sorted(dated, key=lambda pair: pair[0]):
        instant = _instant(message["sentAt"])
        if instant is not None and message["body"]:
            key = (int(instant), message["body"])
            if seen.setdefault(key, message["source"]) != message["source"]:
                continue
        result.append(message)
    return result


def build_unified_conversation(
    member_id: int, reads: list[tuple[ThreadRef, dict[str, Any] | Exception]]
) -> dict[str, Any]:
    """One chat from each thread's read, or the error it raised.

    A thread that is not provably one-to-one with ``member_id`` is left out and
    reported: merging it would put another person's words in this chat.
    """
    threads: list[dict[str, Any]] = []
    chats: list[list[UnifiedMessage]] = []
    section_errors: dict[str, Any] = {}
    name: str | None = None
    for ref, outcome in reads:
        key = f"{ref['source']}.{ref['id']}"
        if isinstance(outcome, Exception):
            section_errors[key] = source_error(outcome)
            continue
        for section, entry in (outcome.get("section_errors") or {}).items():
            section_errors[f"{key}.{section}"] = entry
        thread = outcome.get("conversation")
        if not isinstance(thread, dict) or not _is_one_to_one(
            ref["source"], thread, member_id
        ):
            section_errors[key] = {
                "error_type": "participant_unconfirmed",
                "error_message": (
                    "Left out: this thread could not be confirmed by member id "
                    "as a one-to-one conversation with this person."
                ),
            }
            continue
        for person in thread["participants"]:
            found = (
                _linkedin_member(person)
                if ref["source"] == "linkedin"
                else _member_id(person.get("memberId"))
            )
            if found == member_id:
                name = name or _str(person.get("name"))
        entry = {**ref, "history": thread.get("history")}
        if outcome.get("marked_read") is True:
            entry["markedRead"] = True
        threads.append(entry)
        chats.append(_thread_messages(ref["source"], thread, member_id))
    messages = interleave(chats)
    result: dict[str, Any] = {
        "url": "https://www.linkedin.com/messaging/",
        "sections": {},
        "conversation": {
            "memberId": member_id,
            "name": name,
            "threads": threads,
            "messages": messages,
        },
    }
    if messages:
        result["sections"]["conversation"] = "\n\n".join(
            _render_message(message, name) for message in messages
        )
    if section_errors:
        result["section_errors"] = section_errors
    return result


def _render_message(message: UnifiedMessage, name: str | None) -> str:
    if message["fromViewer"]:
        who = "You"
    else:
        who = message["senderName"] or (name if message["fromViewer"] is False else "?")
    head = " | ".join(
        part for part in (message["sentAt"], message["source"], who or "?") if part
    )
    return "\n".join(
        part for part in (head, message.get("subject"), message["body"]) if part
    )
