"""Unified inbox: participant ids, self-exclusion, merge order and grouping.

Every name and id here is synthetic. Profile ids are built by ``_encoded``,
which writes a member number the way ``member_id_of`` reads it back.
"""

from __future__ import annotations

import base64
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

from fastmcp import FastMCP
from fastmcp.tools import FunctionTool

from datetime import UTC, datetime, timedelta

from linkedin_mcp_server.core.exceptions import (
    AccountRestrictedError,
    LinkedInScraperException,
    RateLimitError,
)
from linkedin_mcp_server.exceptions import AccountCooldownError
from linkedin_mcp_server.scraping.messaging_payload import (
    build_inbox_rows,
    inbox_viewer,
    participant_profile_id,
)
from linkedin_mcp_server.scraping.sales_navigator_inbox_payload import (
    build_participants,
)
from linkedin_mcp_server.scraping.unified_inbox import (
    build_unified_inbox,
    group_people,
    merge_rows,
)
from linkedin_mcp_server.tools.unified_inbox import register_unified_inbox_tools


def _encoded(member: int, kind: int = 0x28) -> str:
    """A synthetic ``AC…`` profile id that decodes to ``member``."""
    raw = bytes([0, kind, 0, 0]) + member.to_bytes(4, "big") + b"synthetic"
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


VIEWER = _encoded(900)
ALICE = _encoded(101)
BOB = _encoded(102)
ALICE_LEAD = _encoded(101, kind=0x2C)


def _member(
    name: str, profile_id: str | None = None, *, url: str | None = None
) -> dict[str, Any]:
    first, _, last = name.partition(" ")
    participant: dict[str, Any] = {
        "participantType": {
            "member": {
                "firstName": {"text": first},
                "lastName": {"text": last},
                "profileUrl": url
                or f"https://www.linkedin.com/in/{profile_id or 'vanity-name'}",
            }
        }
    }
    if profile_id is not None:
        participant["entityUrn"] = (
            f"urn:li:msg_messagingParticipant:urn:li:fsd_profile:{profile_id}"
        )
    return participant


def _conversation(thread: str, *participants: dict[str, Any], at: int = 0):
    return {
        "conversationUrl": f"https://www.linkedin.com/messaging/thread/{thread}/",
        "conversationParticipants": list(participants),
        "lastActivityAt": at,
        "read": False,
        "latestMessage": {"body": {"text": f"preview {thread}"}},
    }


def _inbox(*items: dict[str, Any]) -> dict[str, Any]:
    return {
        "data": {"messengerConversationsByCategoryQuery": {"elements": list(items)}}
    }


class TestParticipantIds:
    def test_id_from_the_participant_urn_and_the_profile_url_agree(self):
        assert participant_profile_id(_member("Alice Example", ALICE)) == ALICE

    def test_id_from_the_profile_url_alone(self):
        participant = _member("Alice Example", url=f"/in/{ALICE}/")
        assert participant_profile_id(participant) == ALICE

    def test_a_vanity_url_is_not_an_id(self):
        participant = _member("Alice Example", url="/in/alice-example/")
        assert participant_profile_id(participant) is None

    def test_two_different_ids_for_one_participant_are_refused(self):
        participant = _member("Alice Example", ALICE, url=f"/in/{BOB}/")
        assert participant_profile_id(participant) is None


class TestViewer:
    def test_the_mailbox_names_the_viewer(self):
        mailbox = {f"urn:li:fsd_profile:{VIEWER}"}
        assert inbox_viewer(mailbox) == (VIEWER, None)

    def test_two_mailboxes_name_no_viewer(self):
        mailbox = {f"urn:li:fsd_profile:{VIEWER}", f"urn:li:fsd_profile:{BOB}"}
        assert inbox_viewer(mailbox) == (None, "mailbox_names_several")

    def test_without_a_mailbox_there_is_no_viewer(self):
        # No fallback: a profile shared by every thread is not proof of you.
        assert inbox_viewer(set()) == (None, "mailbox_missing")


class TestInboxRows:
    def test_rows_leave_out_the_viewer_by_id_and_decode_member_ids(self):
        # The viewer shares Alice's display name: only the id tells them apart.
        payload = _inbox(
            _conversation(
                "2-a",
                _member("Alice Example", ALICE),
                _member("Alice Example", VIEWER),
                at=1_700_000_000_000,
            )
        )
        rows = build_inbox_rows([payload], ["/messaging/thread/2-a/"], VIEWER)
        assert rows == [
            {
                "id": "2-a",
                "participants": [
                    {"name": "Alice Example", "profileId": ALICE, "memberId": 101}
                ],
                "lastActivityAt": "2023-11-14T22:13:20.000+00:00",
                "read": False,
                "preview": "preview 2-a",
            }
        ]

    def test_a_participant_without_an_id_is_dropped_and_the_row_flagged(self):
        # Shown under a vanity URL only, it may be the signed-in member.
        payload = _inbox(
            _conversation(
                "2-a",
                _member("Alice Example", ALICE),
                _member("Vanity Person"),
                _member("Me", VIEWER),
            )
        )
        rows = build_inbox_rows([payload], ["/messaging/thread/2-a/"], VIEWER)
        assert rows[0]["participants"] == [
            {"name": "Alice Example", "profileId": ALICE, "memberId": 101}
        ]
        assert rows[0]["participantsUnconfirmed"] is True

    def test_a_row_that_never_names_the_viewer_is_flagged(self):
        payload = _inbox(_conversation("2-a", _member("Alice Example", ALICE)))
        rows = build_inbox_rows([payload], ["/messaging/thread/2-a/"], VIEWER)
        assert rows[0]["participants"][0]["profileId"] == ALICE
        assert rows[0]["participantsUnconfirmed"] is True

    def test_a_row_naming_the_viewer_by_id_is_not_flagged(self):
        payload = _inbox(
            _conversation("2-a", _member("Alice Example", ALICE), _member("Me", VIEWER))
        )
        rows = build_inbox_rows([payload], ["/messaging/thread/2-a/"], VIEWER)
        assert "participantsUnconfirmed" not in rows[0]


class TestSalesNavigatorMemberId:
    def test_member_id_comes_from_the_member_urn(self):
        urn = f"urn:li:fs_salesProfile:({ALICE_LEAD},NAME_SEARCH,x)"
        profiles = {urn: {"objectUrn": "urn:li:member:555", "fullName": "A"}}
        (participant,) = build_participants([urn], profiles, None) or []
        assert participant["memberId"] == 555

    def test_member_id_is_decoded_from_the_lead_id_without_a_member_urn(self):
        urn = f"urn:li:fs_salesProfile:({ALICE_LEAD},NAME_SEARCH,x)"
        (participant,) = build_participants([urn], {}, None) or []
        assert participant["memberId"] == 101


def _li(thread: str, at: str | None, *people: tuple[str, int | None]):
    return {
        "source": "linkedin",
        "id": thread,
        "participants": [
            {"name": name, "memberId": member, "profileId": None}
            for name, member in people
        ],
        "lastActivityAt": at,
        "unread": False,
        "preview": None,
    }


def _sn(thread: str, at: str | None, *people: tuple[str, int | None]):
    row = _li(thread, at, *people)
    row["source"] = "sales_navigator"
    for participant in row["participants"]:
        del participant["profileId"]
        participant["leadId"] = "lead"
    return row


class TestMerge:
    def test_newest_first_across_timestamp_forms_and_undated_last(self):
        rows = merge_rows(
            [
                _li("li-old", "2026-01-01T10:00:00.000+00:00"),
                _li("li-new", "2026-03-01T10:00:00.000+00:00"),
            ],
            [_sn("sn-undated", None), _sn("sn-mid", "2026-02-01T10:00:00Z")],
        )
        assert [row["id"] for row in rows] == [
            "li-new",
            "sn-mid",
            "li-old",
            "sn-undated",
        ]


class TestGrouping:
    def test_equal_member_ids_group_across_sources(self):
        rows = [
            _li("li-1", None, ("Alice Example", 101)),
            _sn("sn-1", None, ("A. Example", 101)),
        ]
        assert group_people(cast(Any, rows)) == [
            {
                "memberId": 101,
                "name": "Alice Example",
                "sources": ["linkedin", "sales_navigator"],
                "conversations": [
                    {"source": "linkedin", "id": "li-1"},
                    {"source": "sales_navigator", "id": "sn-1"},
                ],
            }
        ]

    def test_two_people_with_one_name_and_different_ids_stay_apart(self):
        rows = [
            _li("li-1", None, ("Sam Same", 101)),
            _sn("sn-1", None, ("Sam Same", 102)),
        ]
        people = group_people(cast(Any, rows))
        assert [(p["memberId"], p["conversations"]) for p in people] == [
            (101, [{"source": "linkedin", "id": "li-1"}]),
            (102, [{"source": "sales_navigator", "id": "sn-1"}]),
        ]

    def test_a_participant_without_a_member_id_joins_nothing(self):
        rows = [
            _li("li-1", None, ("Sam Same", None)),
            _sn("sn-1", None, ("Sam Same", None)),
        ]
        assert group_people(cast(Any, rows)) == []


LI_RESULT = {
    "conversations": [
        {
            "id": "2-li",
            "participants": [
                {"name": "Alice Example", "profileId": ALICE, "memberId": 101}
            ],
            "lastActivityAt": "2026-03-01T10:00:00.000+00:00",
            "read": True,
            "preview": "hi",
        }
    ]
}
SN_RESULT = {
    "conversations": [
        {
            "id": "2-sn",
            "participants": [{"leadId": ALICE_LEAD, "memberId": 101, "name": "Alice"}],
            "unread": True,
            "lastMessageAt": "2026-03-02T10:00:00Z",
            "lastMessagePreview": "hello",
        }
    ]
}


class TestBuild:
    def test_a_failed_source_is_reported_and_the_other_returned(self):
        result = build_unified_inbox(
            {
                "linkedin": LI_RESULT,
                "sales_navigator": LinkedInScraperException("no seat"),
            }
        )
        assert [row["id"] for row in result["conversations"]] == ["2-li"]
        assert result["section_errors"] == {
            "sales_navigator": {
                "error_type": "LinkedInScraperException",
                "error_message": "no seat",
            }
        }

    def test_rows_are_tagged_by_source_and_unread_is_normalised(self):
        result = build_unified_inbox(
            {"linkedin": LI_RESULT, "sales_navigator": SN_RESULT}
        )
        assert [
            (r["source"], r["id"], r["unread"]) for r in result["conversations"]
        ] == [
            ("sales_navigator", "2-sn", True),
            ("linkedin", "2-li", False),
        ]
        assert result["people"][0]["sources"] == ["sales_navigator", "linkedin"]
        assert "section_errors" not in result


async def _tool_fn():
    mcp = FastMCP("test")
    register_unified_inbox_tools(mcp)
    tool = await mcp.get_tool("get_unified_inbox")
    assert tool is not None
    assert tool.annotations is not None and tool.annotations.readOnlyHint is True
    return cast(FunctionTool, tool).fn


class TestTool:
    async def test_one_source_failing_still_returns_the_other(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(side_effect=LinkedInScraperException("broken"))
        extractor.get_sales_navigator_inbox = AsyncMock(return_value=SN_RESULT)
        result = await (await _tool_fn())(mock_context, limit=5, extractor=extractor)
        assert [row["id"] for row in result["conversations"]] == ["2-sn"]
        assert result["section_errors"]["linkedin"]["error_message"] == "broken"
        extractor.get_inbox.assert_awaited_once_with(limit=5)
        call = extractor.get_sales_navigator_inbox.await_args
        assert call is not None and call.args[:2] == (5, "all")

    async def test_the_second_source_failing_keeps_the_first(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(return_value=LI_RESULT)
        extractor.get_sales_navigator_inbox = AsyncMock(
            side_effect=LinkedInScraperException("no seat")
        )
        result = await (await _tool_fn())(mock_context, extractor=extractor)
        assert [row["id"] for row in result["conversations"]] == ["2-li"]
        assert result["section_errors"]["sales_navigator"]["error_message"] == (
            "no seat"
        )

    async def test_a_rate_limit_on_the_first_read_skips_the_second(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(side_effect=RateLimitError("slow down"))
        extractor.get_sales_navigator_inbox = AsyncMock(return_value=SN_RESULT)
        result = await (await _tool_fn())(mock_context, extractor=extractor)
        extractor.get_sales_navigator_inbox.assert_not_awaited()
        assert set(result["section_errors"]) == {"linkedin", "sales_navigator"}
        assert result["conversations"] == []

    async def test_a_restriction_on_the_first_read_skips_the_second(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(side_effect=AccountRestrictedError())
        extractor.get_sales_navigator_inbox = AsyncMock(return_value=SN_RESULT)
        result = await (await _tool_fn())(mock_context, extractor=extractor)
        extractor.get_sales_navigator_inbox.assert_not_awaited()
        errors = result["section_errors"]
        assert errors["linkedin"]["error_type"] == "AccountRestrictedError"
        assert errors["sales_navigator"]["error_type"] == "AccountRestrictedError"

    async def test_a_cooldown_on_the_first_read_skips_the_second(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(side_effect=_cooldown())
        extractor.get_sales_navigator_inbox = AsyncMock(return_value=SN_RESULT)
        result = await (await _tool_fn())(mock_context, extractor=extractor)
        extractor.get_sales_navigator_inbox.assert_not_awaited()
        assert result["section_errors"]["sales_navigator"]["error_type"] == (
            "account_cooldown"
        )

    async def test_a_cooldown_begun_by_the_first_read_skips_the_second(
        self, mock_context, monkeypatch
    ):
        resume = datetime.now(UTC) + timedelta(minutes=30)
        monkeypatch.setattr(
            "linkedin_mcp_server.tools.unified_inbox.cooldown_resume_at",
            lambda store, now: resume,
        )
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(return_value=LI_RESULT)
        extractor.get_sales_navigator_inbox = AsyncMock(return_value=SN_RESULT)
        result = await (await _tool_fn())(mock_context, extractor=extractor)
        extractor.get_sales_navigator_inbox.assert_not_awaited()
        assert [row["id"] for row in result["conversations"]] == ["2-li"]
        error = result["section_errors"]["sales_navigator"]
        assert error["error_type"] == "account_cooldown"
        assert error["resume_at"] == resume.isoformat(timespec="seconds")

    async def test_a_cooldown_on_the_second_read_keeps_the_first(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(return_value=LI_RESULT)
        extractor.get_sales_navigator_inbox = AsyncMock(side_effect=_cooldown())
        result = await (await _tool_fn())(mock_context, extractor=extractor)
        assert [row["id"] for row in result["conversations"]] == ["2-li"]
        assert result["section_errors"]["sales_navigator"]["error_type"] == (
            "account_cooldown"
        )
        extractor.get_sales_navigator_inbox.assert_awaited_once()


def _cooldown() -> AccountCooldownError:
    return AccountCooldownError(
        datetime.now(UTC) + timedelta(minutes=30), reason="synthetic pause"
    )
