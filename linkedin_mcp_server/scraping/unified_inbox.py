"""Merge the LinkedIn and Sales Navigator inbox reads into one list.

Pure: takes the two tools' results (or the error each raised) and never
touches a page. A person is the same across the two inboxes only when the
numeric member id says so; a name never joins two rows, because two members
can share one and one member can be shown under two.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, NotRequired, TypedDict

from linkedin_mcp_server.exceptions import AccountCooldownError, ActionLimitError
from linkedin_mcp_server.scraping.contracts import limit_exceeded_section_error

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


class ConversationRef(TypedDict):
    source: Source
    id: str


class Person(TypedDict):
    memberId: int
    name: str | None
    sources: list[Source]
    conversations: list[ConversationRef]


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


def group_people(rows: list[UnifiedRow]) -> list[Person]:
    """One entry per member id, in the order the merged rows first name them.

    Only an equal ``memberId`` joins conversations; a participant without one
    joins nothing, and its row stays in ``conversations`` alone.
    """
    people: dict[int, Person] = {}
    for row in rows:
        for participant in row["participants"]:
            member_id = participant["memberId"]
            if member_id is None:
                continue
            person = people.setdefault(
                member_id,
                {
                    "memberId": member_id,
                    "name": participant["name"],
                    "sources": [],
                    "conversations": [],
                },
            )
            if person["name"] is None:
                person["name"] = participant["name"]
            if row["source"] not in person["sources"]:
                person["sources"].append(row["source"])
            ref: ConversationRef = {"source": row["source"], "id": row["id"]}
            if ref not in person["conversations"]:
                person["conversations"].append(ref)
    return list(people.values())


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
    for source in SOURCES:
        outcome = results.get(source)
        if outcome is None:
            continue
        if isinstance(outcome, Exception):
            section_errors[source] = source_error(outcome)
            continue
        reader = linkedin_rows if source == "linkedin" else sales_navigator_rows
        per_source[source] = reader(outcome)
        for name, entry in (outcome.get("section_errors") or {}).items():
            section_errors[f"{source}.{name}"] = entry
    rows = merge_rows(*per_source.values())
    result: dict[str, Any] = {
        "url": "https://www.linkedin.com/messaging/",
        "sections": {},
        "conversations": rows,
        "people": group_people(rows),
    }
    if text := render_rows(rows):
        result["sections"]["inbox"] = text
    if section_errors:
        result["section_errors"] = section_errors
    return result


def render_rows(rows: list[UnifiedRow]) -> str:
    """One line per conversation, for clients that read only the text."""
    lines: list[str] = []
    for row in rows:
        names = ", ".join(p["name"] or "?" for p in row["participants"]) or "?"
        parts = [
            row["source"],
            names,
            row["lastActivityAt"] or "",
            "unread" if row["unread"] else "",
            row["preview"] or "",
            row["id"],
        ]
        lines.append(" | ".join(part for part in parts if part))
    return "\n".join(lines)
