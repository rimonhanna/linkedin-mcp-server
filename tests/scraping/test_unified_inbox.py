"""Unified inbox: participant ids, self-exclusion, merge order and grouping.

Every name and id here is synthetic. Profile ids are built by ``_encoded``,
which writes a member number the way ``member_id_of`` reads it back.
"""

from __future__ import annotations

import base64
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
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
    build_unified_conversation,
    build_unified_inbox,
    join_people,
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


def _threads(rows: list[Any]) -> list[list[str]]:
    return [[t["id"] for t in row["threads"]] for row in join_people(cast(Any, rows))]


class TestOneRowPerPerson:
    def test_threads_with_one_member_id_become_one_row(self):
        first = _li("li-1", "2026-03-01T10:00:00Z", ("Alice Example", 101))
        second = _sn("sn-1", "2026-02-01T10:00:00Z", ("A. Example", 101))
        second["unread"] = True
        (row,) = join_people(cast(Any, [first, second]))
        assert row["sources"] == ["linkedin", "sales_navigator"]
        assert [t["id"] for t in row["threads"]] == ["li-1", "sn-1"]
        assert row["participants"] == [
            {
                "name": "Alice Example",
                "memberId": 101,
                "profileId": None,
                "leadId": "lead",
            }
        ]
        assert row["lastActivityAt"] == "2026-03-01T10:00:00Z"
        assert row["unread"] is True

    def test_two_threads_in_one_inbox_join_too(self):
        rows = [_li("li-1", None, ("A", 101)), _li("li-2", None, ("A", 101))]
        assert _threads(rows) == [["li-1", "li-2"]]

    def test_one_name_with_different_ids_stays_apart(self):
        rows = [_li("li-1", None, ("Sam", 101)), _sn("sn-1", None, ("Sam", 102))]
        assert _threads(rows) == [["li-1"], ["sn-1"]]

    def test_people_without_a_member_id_stay_apart(self):
        rows = [_li("li-1", None, ("Sam", None)), _sn("sn-1", None, ("Sam", None))]
        assert _threads(rows) == [["li-1"], ["sn-1"]]

    def test_a_group_chat_stays_apart_from_its_members_own_chat(self):
        rows = [
            _li("li-group", None, ("Alice", 101), ("Bob", 102)),
            _sn("sn-1", None, ("Alice", 101)),
        ]
        assert _threads(rows) == [["li-group"], ["sn-1"]]

    def test_an_unconfirmed_row_joins_nothing(self):
        unconfirmed = _li("li-1", None, ("Alice", 101))
        unconfirmed["participantsUnconfirmed"] = True
        rows = [unconfirmed, _sn("sn-1", None, ("Alice", 101))]
        assert _threads(rows) == [["li-1"], ["sn-1"]]


def _li_person(name: str, profile_id: str) -> dict[str, Any]:
    return {
        "name": name,
        "providerIdentity": (
            f"urn:li:msg_messagingParticipant:urn:li:fsd_profile:{profile_id}"
        ),
    }


def _li_chat(*messages: tuple[str, str, str], people=(ALICE, VIEWER)):
    return {
        "conversation": {
            "participants": [_li_person(f"P {i}", i) for i in people],
            "messages": [
                {"id": at, "sentAt": at, "body": body, "sender": _li_person("P", who)}
                for at, body, who in messages
            ],
            "history": {"stopReason": "short_batch"},
        }
    }


def _sn_chat(*messages: tuple[str, str, bool], member: int = 101):
    return {
        "conversation": {
            "participants": [{"leadId": "x", "memberId": member, "name": "Alice"}],
            "messages": [
                {"id": at, "sentAt": at, "body": body, "fromViewer": mine}
                | ({} if mine else {"senderLeadId": "x"})
                for at, body, mine in messages
            ],
            "history": {"batches": 1, "complete": True},
        }
    }


LI_REF: Any = {"source": "linkedin", "id": "2-li"}
SN_REF: Any = {"source": "sales_navigator", "id": "2-sn"}


def _chat(*reads: Any) -> dict[str, Any]:
    return build_unified_conversation(101, list(reads))


class TestOneChat:
    def test_messages_of_both_threads_interleave_by_time(self):
        result = _chat(
            (
                LI_REF,
                _li_chat(
                    ("2026-01-01T10:00:00.500+00:00", "one", ALICE),
                    ("2026-01-03T10:00:00.000+00:00", "three", VIEWER),
                ),
            ),
            (SN_REF, _sn_chat(("2026-01-02T10:00:00Z", "two", True))),
        )
        messages = result["conversation"]["messages"]
        assert [(m["body"], m["source"], m["fromViewer"]) for m in messages] == [
            ("one", "linkedin", False),
            ("two", "sales_navigator", True),
            ("three", "linkedin", True),
        ]
        assert "section_errors" not in result

    def test_a_message_in_both_inboxes_is_kept_once(self):
        result = _chat(
            (LI_REF, _li_chat(("2026-01-01T10:00:00.500+00:00", "hi", ALICE))),
            (SN_REF, _sn_chat(("2026-01-01T10:00:00Z", "hi", False))),
        )
        assert len(result["conversation"]["messages"]) == 1

    def test_a_text_repeated_in_one_inbox_is_two_messages(self):
        result = _chat(
            (
                LI_REF,
                _li_chat(
                    ("2026-01-01T10:00:00.100+00:00", "hi", ALICE),
                    ("2026-01-01T10:00:00.900+00:00", "hi", ALICE),
                ),
            )
        )
        assert len(result["conversation"]["messages"]) == 2

    def test_a_message_without_a_body_shows_linkedins_own_text(self):
        chat = _li_chat(("2026-01-01T10:00:00Z", "", ALICE))
        del chat["conversation"]["messages"][0]["body"]
        chat["conversation"]["messages"][0]["fallbackText"] = "Alice shared a post"
        (message,) = _chat((LI_REF, chat))["conversation"]["messages"]
        assert message["body"] == "Alice shared a post"

    def test_a_sales_navigator_message_without_an_author_is_nobodys(self):
        chat = _sn_chat(("2026-01-01T10:00:00Z", "You accepted", False))
        del chat["conversation"]["messages"][0]["senderLeadId"]
        result = _chat((SN_REF, chat))
        assert result["conversation"]["messages"][0]["fromViewer"] is None
        assert "Alice" not in result["sections"]["conversation"]

    def test_a_confirmed_mark_read_is_reported(self):
        chat = _sn_chat(("2026-01-01T10:00:00Z", "hi", True)) | {"marked_read": True}
        (thread,) = _chat((SN_REF, chat))["conversation"]["threads"]
        assert thread["markedRead"] is True
        inbox = build_unified_inbox(
            {
                "linkedin": LI_RESULT,
                "sales_navigator": SN_RESULT | {"marked_read": True},
            }
        )
        assert inbox["marked_read"] is True

    def test_another_persons_thread_is_left_out(self):
        result = _chat(
            (LI_REF, _li_chat(("2026-01-01T10:00:00Z", "mine", ALICE))),
            (SN_REF, _sn_chat(("2026-01-02T10:00:00Z", "theirs", False), member=102)),
        )
        assert [m["body"] for m in result["conversation"]["messages"]] == ["mine"]
        error = result["section_errors"]["sales_navigator.2-sn"]
        assert error["error_type"] == "participant_unconfirmed"

    def test_a_linkedin_group_is_left_out(self):
        chat = _li_chat(
            ("2026-01-01T10:00:00Z", "group", BOB), people=(ALICE, BOB, VIEWER)
        )
        result = _chat((LI_REF, chat))
        assert result["conversation"]["messages"] == []
        assert "linkedin.2-li" in result["section_errors"]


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


def _ids(result: dict[str, Any]) -> list[str]:
    return [t["id"] for row in result["conversations"] for t in row["threads"]]


class TestBuild:
    def test_a_failed_source_is_reported_and_the_other_returned(self):
        result = build_unified_inbox(
            {
                "linkedin": LI_RESULT,
                "sales_navigator": LinkedInScraperException("no seat"),
            }
        )
        assert _ids(result) == ["2-li"]
        assert result["section_errors"] == {
            "sales_navigator": {
                "error_type": "LinkedInScraperException",
                "error_message": "no seat",
            }
        }

    def test_one_person_in_both_inboxes_is_one_row(self):
        result = build_unified_inbox(
            {"linkedin": LI_RESULT, "sales_navigator": SN_RESULT}
        )
        (row,) = result["conversations"]
        assert [(t["source"], t["id"], t["unread"]) for t in row["threads"]] == [
            ("sales_navigator", "2-sn", True),
            ("linkedin", "2-li", False),
        ]
        assert row["preview"] == "hello"
        assert "section_errors" not in result


async def _tool_fn(name: str = "get_unified_inbox"):
    mcp = FastMCP("test")
    register_unified_inbox_tools(mcp)
    tool = await mcp.get_tool(name)
    assert tool is not None
    assert tool.annotations is not None and tool.annotations.readOnlyHint is True
    return cast(FunctionTool, tool).fn


class TestTool:
    async def test_one_source_failing_still_returns_the_other(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(side_effect=LinkedInScraperException("broken"))
        extractor.get_sales_navigator_inbox = AsyncMock(return_value=SN_RESULT)
        result = await (await _tool_fn())(mock_context, limit=5, extractor=extractor)
        assert _ids(result) == ["2-sn"]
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
        assert _ids(result) == ["2-li"]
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
        assert _ids(result) == ["2-li"]
        error = result["section_errors"]["sales_navigator"]
        assert error["error_type"] == "account_cooldown"
        assert error["resume_at"] == resume.isoformat(timespec="seconds")

    async def test_a_cooldown_on_the_second_read_keeps_the_first(self, mock_context):
        extractor = MagicMock()
        extractor.get_inbox = AsyncMock(return_value=LI_RESULT)
        extractor.get_sales_navigator_inbox = AsyncMock(side_effect=_cooldown())
        result = await (await _tool_fn())(mock_context, extractor=extractor)
        assert _ids(result) == ["2-li"]
        assert result["section_errors"]["sales_navigator"]["error_type"] == (
            "account_cooldown"
        )
        extractor.get_sales_navigator_inbox.assert_awaited_once()


class TestConversationTool:
    async def test_reads_each_thread_and_returns_one_chat(self, mock_context):
        extractor = MagicMock()
        extractor.get_conversation = AsyncMock(
            return_value=_li_chat(("2026-01-01T10:00:00Z", "one", ALICE))
        )
        extractor.get_sales_navigator_conversation = AsyncMock(
            return_value=_sn_chat(("2026-01-02T10:00:00Z", "two", True))
        )
        fn = await _tool_fn("get_unified_conversation")
        result = await fn(mock_context, 101, ["2-li"], ["2-sn"], extractor=extractor)
        assert [m["body"] for m in result["conversation"]["messages"]] == ["one", "two"]
        call = extractor.get_sales_navigator_conversation.await_args
        assert call is not None and call.args == ("2-sn", None, 0)

    async def test_a_rate_limit_stops_the_remaining_reads(self, mock_context):
        extractor = MagicMock()
        extractor.get_conversation = AsyncMock(side_effect=RateLimitError("slow"))
        extractor.get_sales_navigator_conversation = AsyncMock()
        fn = await _tool_fn("get_unified_conversation")
        result = await fn(
            mock_context, 101, ["2-a", "2-b"], ["2-sn"], extractor=extractor
        )
        extractor.get_conversation.assert_awaited_once()
        extractor.get_sales_navigator_conversation.assert_not_awaited()
        assert set(result["section_errors"]) == {
            "linkedin.2-a",
            "linkedin.2-b",
            "sales_navigator.2-sn",
        }

    async def test_a_thread_named_twice_is_read_once(self, mock_context):
        extractor = MagicMock()
        extractor.get_conversation = AsyncMock(return_value=_li_chat())
        fn = await _tool_fn("get_unified_conversation")
        url = "https://www.linkedin.com/messaging/thread/2-li/"
        await fn(mock_context, 101, ["2-li", url], extractor=extractor)
        extractor.get_conversation.assert_awaited_once()

    async def test_the_time_limit_keeps_the_threads_already_read(
        self, mock_context, monkeypatch
    ):
        monkeypatch.setattr(
            "linkedin_mcp_server.tools.unified_inbox._deadline", lambda timeout: 0.0
        )
        extractor = MagicMock()
        extractor.get_conversation = AsyncMock(
            return_value=_li_chat(("2026-01-01T10:00:00Z", "one", ALICE))
        )
        fn = await _tool_fn("get_unified_conversation")
        result = await fn(mock_context, 101, ["2-a", "2-b"], extractor=extractor)
        extractor.get_conversation.assert_awaited_once()
        assert len(result["conversation"]["messages"]) == 1
        assert "time limit" in result["section_errors"]["linkedin.2-b"]["error_message"]

    async def test_no_thread_ids_is_refused_before_the_browser(self, mock_context):
        fn = await _tool_fn("get_unified_conversation")
        extractor = MagicMock()
        with pytest.raises(ToolError, match="at least one"):
            await fn(mock_context, 101, extractor=extractor)
        assert extractor.mock_calls == []


def _cooldown() -> AccountCooldownError:
    return AccountCooldownError(
        datetime.now(UTC) + timedelta(minutes=30), reason="synthetic pause"
    )
