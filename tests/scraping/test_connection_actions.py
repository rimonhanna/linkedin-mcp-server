"""Tests for the invitation-action owner.

The write gate is what most of these hold: the Connect control may only be
clicked once the profile classified as ``connectable`` from a ``_connect``
connect-state key, and the one other thing allowed to open an invite dialog
— the note-quota probe — never clicks a primary button. Every case that
reaches a decision drives the real classifier from structural signals; no
case reads a label.

``tests/test_action_signals_dom.py`` covers the other half, where the
programs run against a real DOM in four label sets. Here ``page.evaluate`` is
a mock, so the JS never executes and the signals are supplied directly.
"""

from __future__ import annotations

from typing import Any
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from patchright.async_api import TimeoutError as PlaywrightTimeoutError

from linkedin_mcp_server.scraping.connection import ActionSignals
from linkedin_mcp_server.scraping.connection_actions import (
    _DIALOG_SELECTOR,
    _MODAL_DIALOG_INDEX_JS,
    _INVITE_DIALOG_SNAPSHOT_JS,
    _SENT_LIST_HAS_USER_JS,
    ACTION_SIGNALS_JS,
    CLICK_CONNECT_JS,
    ConnectionActions,
    _DialogNotReady,
    _InviteDialog,
)
from linkedin_mcp_server.scraping.navigation import PageNavigator
from linkedin_mcp_server.scraping.session import ScrapingSession

PREMIUM_MESSAGE = (
    "Wysyłaj nieograniczoną liczbę spersonalizowanych zaproszeń dzięki Premium"
)
INVITE_URL = "https://www.linkedin.com/preload/custom-invite/?vanityName=testuser"
DIALOG_TEXT = "Invite Jane to connect Add a note Send without a note"
#: The settled invite modal ``_ready_dialog`` hands back: no email field.
READY = _InviteDialog(index=0, buttons=2, textareas=0, email_input=False, text="")
LIMIT_DIALOG_TEXT = "You've reached the weekly invitation limit Got it"


def _actions(page, read_main_profile: Any = None) -> ConnectionActions:
    """Wire the connection owner the way the facade does.

    The facade hands over one main-profile read and nothing else of the
    person workflow, so the borrow is the whole collaborator surface a test
    has to supply. The default refuses the call: a case that never reads a
    profile should not be able to, and one that does says which texts it
    expects.
    """

    async def unread(_username: str) -> dict[str, Any]:
        raise AssertionError("this case does not read a profile")

    session = ScrapingSession(page)
    return ConnectionActions(
        session,
        PageNavigator(session),
        read_main_profile if read_main_profile is not None else unread,
    )


def _reads(*texts: str) -> AsyncMock:
    """Script the main-profile read: one answer per call, in order.

    A single text answers every call, which is what the states that never
    re-read need. Two or more script the verification re-reads an action
    performs, and a further call raises ``StopIteration`` rather than
    quietly repeating the last page.
    """
    pages = [
        {
            "url": "https://www.linkedin.com/in/testuser/",
            "sections": {"main_profile": text} if text else {},
        }
        for text in texts
    ]
    if len(pages) == 1:
        return AsyncMock(return_value=pages[0])
    return AsyncMock(side_effect=pages)


def _scope_dialog(mock_page, *, buttons: MagicMock, textarea: MagicMock) -> MagicMock:
    """Wire ``page.locator(dialog).nth(i)`` down to the two doubles.

    Every dialog control is reached through ``_invite_dialog``, so a flat
    ``page.locator`` routed by selector never hands out its buttons: the
    scoped chain is ``dialogs -> dialog -> dialog.locator(selector)``, and
    it starts from the modal index the page reports. The index script is
    answered with 0 here so the chain resolves at all; there is no
    ``.first`` on the dialogs double, so a read that fell back to it would
    reach an unawaitable control rather than these. Which index the script
    picks is ``TestInviteDialogScope``'s business.
    """
    dialog = MagicMock()
    dialog.locator = MagicMock(
        side_effect=lambda selector: textarea if "textarea" in selector else buttons
    )
    dialogs = MagicMock(spec=["nth"])
    dialogs.nth = MagicMock(return_value=dialog)
    mock_page.locator = MagicMock(return_value=dialogs)
    _modal_at(mock_page, 0)
    return dialog


def _modal_at(mock_page, index: int) -> None:
    """Have the page report the invite modal at ``index`` (-1: none open).

    Every ``page.evaluate`` answers with it, which is fine for the one other
    script the submit path runs unpatched (the button dump, logged and
    otherwise ignored).
    """
    mock_page.evaluate = AsyncMock(return_value=index)


def _no_poll_sleep():
    return patch(
        "linkedin_mcp_server.scraping.connection_actions.asyncio.sleep",
        new_callable=AsyncMock,
    )


def _signals(
    top_card: bool = True,
    edit: bool = False,
    pending: bool = False,
    connect: bool = False,
    menu: bool = True,
    recommendation: bool = False,
    ignore: bool = False,
    message_in_menu: bool = False,
    compose: bool = False,
) -> ActionSignals:
    return ActionSignals(
        has_top_card=top_card,
        has_edit_intro_anchor=edit,
        has_pending_item=pending,
        has_connect_item=connect,
        menu_read=menu,
        has_recommendation_link=recommendation,
        has_ignore_item=ignore,
        has_message_item_in_menu=message_in_menu,
        has_compose_anchor_in_top_card=compose,
    )


def _patch_signals(actions: ConnectionActions, *signals: ActionSignals):
    """Script the signal reads: one answer for every call, or one per call."""
    if len(signals) == 1:
        return patch.object(
            actions,
            "_read_action_signals",
            new_callable=AsyncMock,
            return_value=signals[0],
        )
    return patch.object(
        actions,
        "_read_action_signals",
        new_callable=AsyncMock,
        side_effect=list(signals),
    )


CONNECTABLE = _signals(connect=True)
INCOMING = _signals(ignore=True, message_in_menu=True)
FOLLOW_ONLY = _signals(compose=True)
UNREADABLE_MENU = _signals(menu=False, compose=True)


class TestConnectWithPerson:
    async def test_connectable_clicks_connect_and_verifies(self, mock_page):
        """Connect click: dialog opens, submit succeeds, sent list has it.

        The profile is read once and nothing navigates: the click happens on
        the loaded page, and the sent-invitations list (patched here) is the
        only verification.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nFollow\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))
        _modal_at(mock_page, 0)

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ) as mock_click,
            patch.object(
                PageNavigator,
                "_navigate_to_page",
                new_callable=AsyncMock,
            ) as mock_nav,
            patch.object(
                actions,
                "_ready_dialog",
                new_callable=AsyncMock,
                return_value=READY,
            ),
            patch.object(
                actions,
                "_dialog_is_closed",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_click_dialog_primary_button",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connected"
        assert result["note_sent"] is False
        assert "sent invitations list" in result["message"]
        mock_click.assert_awaited_once()
        mock_sent.assert_awaited_once_with("testuser")
        mock_nav.assert_not_awaited()

    async def test_send_unverified_when_the_sent_list_cannot_be_read(self, mock_page):
        """The write happened; a read that raises must not hide it.

        The exception is the caller's only clue, so its text travels in the
        message, and ``note_sent`` keeps what the submit reported: nothing
        about a failed read says the note went nowhere.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions,
                "_submit_invite_dialog",
                new_callable=AsyncMock,
                return_value=(True, True, None, DIALOG_TEXT, None),
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                side_effect=RuntimeError("boom"),
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser", note="Hello")

        assert result["status"] == "send_unverified"
        assert result["note_sent"] is True
        assert "boom" in result["message"]
        assert result["message"].startswith("Submitted the invite dialog")
        mock_sent.assert_awaited_once_with("testuser")

    async def test_connectable_not_sent_when_absent_from_sent_list(self, mock_page):
        """Dialog submitted but the sent list has no row for the user → not_sent.

        Same flow as the connected case with one answer flipped, so the
        sent-list hit is what ``connected`` rests on. LinkedIn closes a
        weekly-limit dialog on its last button exactly like the invite
        dialog, which is why the dialog text travels in the message.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))
        _modal_at(mock_page, 0)

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions, "_dialog_is_closed", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=LIMIT_DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_click_dialog_primary_button",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "not_sent"
        assert result["note_sent"] is False
        assert "does not appear in the sent invitations list" in result["message"]
        assert f"Dialog text: {LIMIT_DIALOG_TEXT}" in result["message"]
        mock_sent.assert_awaited_once_with("testuser")

    async def test_sent_list_miss_with_pending_profile_is_unverified(self, mock_page):
        """A real Send was clicked and the profile now reads Pending.

        The sent list can lag a delivered invite; reporting not_sent there
        invites a duplicate, so the profile is re-read and Pending wins over
        the miss as send_unverified.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        reads = _reads(text, text)
        actions = _actions(mock_page, reads)

        with (
            _patch_signals(actions, CONNECTABLE, _signals(pending=True)),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions,
                "_submit_invite_dialog",
                new_callable=AsyncMock,
                return_value=(True, False, None, DIALOG_TEXT, None),
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "send_unverified"
        assert "Pending" in result["message"]
        assert "does not list the invitation" in result["message"]
        assert f"Dialog text: {DIALOG_TEXT}" in result["message"]
        assert reads.await_count == 2

    @pytest.mark.parametrize(
        ("listed", "status"),
        [(False, "dialog_not_ready"), (True, "connected")],
    )
    async def test_dialog_not_ready_is_checked_against_the_sent_list(
        self, mock_page, listed, status
    ):
        """Nothing in the dialog was clicked, but the Connect click may have sent."""
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions,
                "_submit_invite_dialog",
                new_callable=AsyncMock,
                side_effect=_DialogNotReady("no Send button", "0 notifications"),
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=listed,
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == status
        mock_sent.assert_awaited_once_with("testuser")
        if not listed:
            assert "no Send button" in result["message"]
            assert "Nothing in the dialog was clicked" in result["message"]
            assert "sent invitations list does not show" in result["message"]
            assert "Dialog text: 0 notifications" in result["message"]

    async def test_a_notice_without_send_is_unavailable_not_retryable(self, mock_page):
        """A weekly-limit notice has text but no Send: never dialog_not_ready.

        dialog_not_ready invites a retry; a limit must not be retried, so a
        dialog with text of its own and no Send keeps the unsubmittable
        outcome with LinkedIn's words, and nothing in it is clicked.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))
        _modal_at(mock_page, 0)
        notice = _InviteDialog(
            index=0,
            buttons=1,
            textareas=0,
            email_input=False,
            text=LIMIT_DIALOG_TEXT,
            actionable=1,
            send=False,
        )

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(
                actions,
                "_dialog_snapshot",
                new_callable=AsyncMock,
                return_value=notice,
            ),
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=LIMIT_DIALOG_TEXT,
            ),
            patch.object(
                actions, "_click_dialog_primary_button", new_callable=AsyncMock
            ) as mock_send,
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
            patch.object(
                actions, "_invitation_in_sent_list", new_callable=AsyncMock
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert f"Dialog text: {LIMIT_DIALOG_TEXT}" in result["message"]
        mock_send.assert_not_awaited()
        mock_dismiss.assert_awaited_once()
        mock_sent.assert_not_awaited()

    async def test_email_gated_dialog_is_unavailable_and_never_sent(self, mock_page):
        """An invite modal asking for the member's email is not submitted.

        The shape measured on 2026-11-11: two buttons, no textarea, and an
        email field. The server has no address to give, so the dialog is
        dismissed, nothing in it is clicked, and the existing status for an
        unsubmittable dialog carries LinkedIn's own words.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))
        _modal_at(mock_page, 0)
        email_text = (
            "Connect To verify this member knows you, please enter their email"
            " to connect. Add a note Send without a note"
        )
        gated = _InviteDialog(
            index=0, buttons=2, textareas=0, email_input=True, text=email_text
        )

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=gated
            ),
            patch.object(
                actions, "_dialog_text", new_callable=AsyncMock, return_value=email_text
            ),
            patch.object(
                actions, "_click_dialog_primary_button", new_callable=AsyncMock
            ) as mock_send,
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
            patch.object(
                actions, "_invitation_in_sent_list", new_callable=AsyncMock
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser", note="Hi")

        assert result["status"] == "connect_unavailable"
        assert f"Dialog text: {email_text}" in result["message"]
        mock_send.assert_not_awaited()
        mock_dismiss.assert_awaited_once()
        mock_sent.assert_not_awaited()

    async def test_unsettled_dialog_is_dismissed_not_submitted(self, mock_page):
        """A modal that never renders or settles is reported, not acted on."""
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))
        _modal_at(mock_page, 0)

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(
                actions, "_dialog_text", new_callable=AsyncMock, return_value="Conn"
            ),
            patch.object(
                actions, "_click_dialog_primary_button", new_callable=AsyncMock
            ) as mock_send,
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "dialog_not_ready"
        assert "Dialog text: Conn" in result["message"]
        assert "does not show an invitation" in result["message"]
        mock_send.assert_not_awaited()
        mock_dismiss.assert_awaited_once()

    @pytest.mark.parametrize("capture_fails", [False, True])
    async def test_unready_dialog_writes_diagnostics_best_effort(
        self, mock_page, tmp_path, capture_fails
    ):
        """The never-rendered modal leaves evidence; a failed capture changes nothing."""
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))
        _modal_at(mock_page, 0)
        mock_page.screenshot = AsyncMock()
        trace_dir = patch(
            "linkedin_mcp_server.scraping.connection_actions.get_trace_dir",
            side_effect=RuntimeError("boom") if capture_fails else None,
            return_value=tmp_path,
        )

        with (
            trace_dir,
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(
                actions, "_dialog_text", new_callable=AsyncMock, return_value=""
            ),
            patch.object(actions, "_dismiss_dialog", new_callable=AsyncMock),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "dialog_not_ready"
        attached = {c.args[0] for c in mock_page.on.call_args_list}
        assert {"response", "requestfailed", "console"} <= attached
        assert mock_page.remove_listener.call_count == len(attached)
        reports = list(tmp_path.glob("invite-dialog-not-ready-*.json"))
        if capture_fails:
            assert reports == []
        else:
            assert len(reports) == 1
            assert set(json.loads(reports[0].read_text())) == {
                "dom",
                "requests",
                "console_errors",
            }
            mock_page.screenshot.assert_awaited_once()

    async def test_connectable_no_dialog_returns_dialog_not_found(self, mock_page):
        """Click opened nothing and nothing was sent → dialog_not_found.

        The message carries the landing URL, the selector and whatever
        live-region notice LinkedIn put on the page, read before the
        sent-list check navigates away, so the caller can tell a refusal
        from a selector miss without a second run.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))
        landed = "https://www.linkedin.com/in/testuser/"
        mock_page.url = landed
        order: list[str] = []

        async def alerts() -> str:
            order.append("alerts")
            return "You have too many pending invitations"

        async def sent(_username: str) -> bool:
            order.append("sent")
            return False

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(actions, "_page_alerts", side_effect=alerts),
            patch.object(actions, "_invitation_in_sent_list", side_effect=sent),
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "dialog_not_found"
        assert INVITE_URL not in result["message"]
        assert f"landed on {landed}" in result["message"]
        assert repr(_DIALOG_SELECTOR) in result["message"]
        assert "Page notice: You have too many pending invitations" in result["message"]
        assert order == ["alerts", "sent"]

    async def test_no_dialog_but_listed_is_connected_without_a_note(self, mock_page):
        """The Connect click itself may send the invite; the sent list says so.

        Reporting that as dialog_not_found would hide a real invitation from
        the caller and from the invite counter.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(
                actions, "_page_alerts", new_callable=AsyncMock, return_value=""
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=True,
            ),
        ):
            result = await actions.connect_with_person("testuser", note="Hello")

        assert result["status"] == "connected"
        assert result["note_sent"] is False
        assert "no note was attached" in result["message"]

    async def test_no_dialog_and_unreadable_sent_list_is_unverified(self, mock_page):
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(
                actions, "_page_alerts", new_callable=AsyncMock, return_value=""
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                side_effect=RuntimeError("boom"),
            ),
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "send_unverified"
        assert result["message"].startswith("Clicked Connect; no invite dialog")

    async def test_no_dialog_message_omits_notice_when_page_has_none(self, mock_page):
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(
                actions, "_page_alerts", new_callable=AsyncMock, return_value=""
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "dialog_not_found"
        assert "Page notice" not in result["message"]

    async def test_unsubmittable_dialog_returns_connect_unavailable(self, mock_page):
        """A dialog opened but its primary button never landed → connect_unavailable.

        Distinct from no dialog at all: the text of what LinkedIn showed is
        the only clue to why, so it rides along in the message.
        """
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions,
                "_submit_invite_dialog",
                new_callable=AsyncMock,
                return_value=(False, False, None, LIMIT_DIALOG_TEXT, None),
            ),
            patch.object(
                actions, "_invitation_in_sent_list", new_callable=AsyncMock
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert f"Dialog text: {LIMIT_DIALOG_TEXT}" in result["message"]
        mock_sent.assert_not_awaited()

    async def test_connect_click_that_does_not_land_sends_nothing(self, mock_page):
        text = "Jane\n\n· 3rd\n\nEngineer\n\nConnect\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, CONNECTABLE),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=False
            ),
            patch.object(
                actions, "_submit_invite_dialog", new_callable=AsyncMock
            ) as mock_submit,
            patch.object(
                actions, "_invitation_in_sent_list", new_callable=AsyncMock
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert "could not be clicked" in result["message"]
        mock_submit.assert_not_awaited()
        mock_sent.assert_not_awaited()

    async def test_returns_already_connected_via_recommendation_links(self, mock_page):
        """1st-degree detected via the menu's recommendation URLs."""
        text = "Collin\n\n· 1st\n\nEngineer\n\nMessage\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, _signals(recommendation=True, compose=True)),
            patch.object(
                actions, "_invitation_in_sent_list", new_callable=AsyncMock
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "already_connected"
        mock_sent.assert_not_awaited()

    async def test_returns_self_profile_via_edit_intro_anchor(self, mock_page):
        """Editing-your-own-profile anchor blocks connect attempts."""
        actions = _actions(mock_page, _reads("Daniel\n\nEdit profile\n"))

        with _patch_signals(actions, _signals(edit=True, menu=False)):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert "own profile" in result["message"]

    async def test_follow_only_does_not_send(self, mock_page):
        """The menu was read and offers no Connect: nothing is clicked.

        Critical write-gate guardrail — no click, no navigation, no submit.
        The sent list is still asked, because a menu caught mid-render looks
        exactly like this one, and its miss leaves the answer as it was.
        """
        text = "Public Figure\n\n· 3rd+\n\nCEO\n\nFollow\nMessage\nMore\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, FOLLOW_ONLY),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ) as mock_click,
            patch.object(
                PageNavigator, "_navigate_to_page", new_callable=AsyncMock
            ) as mock_nav,
            patch.object(
                actions,
                "_submit_invite_dialog",
                new_callable=AsyncMock,
                # A successful submit, so a gate that stopped holding reports
                # the send it made rather than crashing on the mock.
                return_value=(True, False, None, DIALOG_TEXT, None),
            ) as mock_submit,
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert "did not expose a usable Connect action" in result["message"]
        assert result.get("note_sent") is False or "note_sent" not in result
        mock_click.assert_not_awaited()
        mock_nav.assert_not_awaited()
        mock_submit.assert_not_awaited()
        mock_sent.assert_awaited_once_with("testuser")

    async def test_follow_only_on_the_sent_list_is_pending(self, mock_page):
        """A menu without a Connect or Pending item is not proof of either."""
        text = "Public Figure\n\n· 3rd+\n\nCEO\n\nFollow\nMore\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, FOLLOW_ONLY),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock
            ) as mock_click,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "pending"
        mock_click.assert_not_awaited()

    async def test_half_an_incoming_request_is_not_called_follow_only(self, mock_page):
        """An Ignore icon with Message in the top card: say so, don't guess."""
        text = "Public Figure\n\n· 2nd\n\nCEO\n\nMessage\nMore\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(
                actions, _signals(ignore=True, message_in_menu=True, compose=True)
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch.object(
                actions, "_click_incoming_accept", new_callable=AsyncMock
            ) as mock_accept,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert "Could not determine" in result["message"]
        assert "usable Connect action" not in result["message"]
        mock_accept.assert_not_awaited()

    async def test_follow_only_with_note_reports_note_limit_from_deeplink_probe(
        self, mock_page
    ):
        """A requested note may reveal Premium quota without submitting."""
        text = "Public Figure\n\n· 3rd+\n\nCEO\n\nFollow\nMessage\nMore\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, FOLLOW_ONLY),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ) as mock_click,
            patch.object(
                PageNavigator, "_navigate_to_page", new_callable=AsyncMock
            ) as mock_nav,
            patch.object(
                actions,
                "_probe_invite_note_limit",
                new_callable=AsyncMock,
                return_value=PREMIUM_MESSAGE,
            ) as mock_probe,
            patch.object(
                actions,
                "_submit_invite_dialog",
                new_callable=AsyncMock,
                return_value=(True, False, None, DIALOG_TEXT, None),
            ) as mock_submit,
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ),
        ):
            result = await actions.connect_with_person("testuser", note="Hello")

        assert result["status"] == "custom_note_limit_reached"
        assert result["message"] == PREMIUM_MESSAGE
        assert result["note_sent"] is False
        mock_nav.assert_awaited_once_with(INVITE_URL)
        mock_probe.assert_awaited_once()
        mock_click.assert_not_awaited()
        mock_submit.assert_not_awaited()

    async def test_unreadable_menu_is_unavailable_not_a_guess(self, mock_page):
        """No menu, no evidence: the answer says so and nothing is sent.

        The sent list is consulted as the fallback and does not list the
        user, which proves nothing either way, so the state stays unread.
        """
        text = "Public Figure\n\n· 3rd+\n\nCEO\n\nFollow\nMessage\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, UNREADABLE_MENU),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock, return_value=True
            ) as mock_click,
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ) as mock_sent,
            patch.object(
                actions, "_submit_invite_dialog", new_callable=AsyncMock
            ) as mock_submit,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert (
            "Could not determine this profile's connection state" in result["message"]
        )
        mock_sent.assert_awaited_once_with("testuser")
        mock_click.assert_not_awaited()
        mock_submit.assert_not_awaited()

    async def test_unreadable_menu_falls_back_to_the_sent_list(self, mock_page):
        """Port of upstream 4e52a07: the sent list can still prove pending."""
        text = "Frank\n\n· 2nd\n\nFounder\n\nMessage\nMore\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, UNREADABLE_MENU),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock
            ) as mock_click,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "pending"
        mock_click.assert_not_awaited()

    async def test_returns_pending(self, mock_page):
        """A ``_pending`` connect-state key in the menu → pending.

        Read straight from the menu, so no sent-list navigation, no click,
        and no action taken on the invitation already out: withdrawing it
        is what the Pending control does.
        """
        text = "Frank\n\n· 3rd\n\nFounder\n\nMessage\nMore\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, _signals(pending=True, compose=True)),
            patch.object(
                PageNavigator, "_navigate_to_page", new_callable=AsyncMock
            ) as mock_nav,
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock
            ) as mock_click,
            patch.object(
                actions, "_click_incoming_accept", new_callable=AsyncMock
            ) as mock_accept,
            patch.object(
                actions, "_invitation_in_sent_list", new_callable=AsyncMock
            ) as mock_sent,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "pending"
        mock_nav.assert_not_awaited()
        mock_click.assert_not_awaited()
        mock_accept.assert_not_awaited()
        mock_sent.assert_not_awaited()

    async def test_returns_incoming_request_accepted(self, mock_page):
        """Structural detection + structural accept click, German locale."""
        pre = "Eric\n\n· 2.\n\nAachen\n\nAnnehmen\nMehr\nInfo\n"
        post = "Eric\n\n· 1.\n\nAachen\n\nNachricht\nMehr\nInfo\n"
        actions = _actions(mock_page, _reads(pre, post))

        with (
            _patch_signals(
                actions,
                INCOMING,
                _signals(recommendation=True, compose=True),
            ),
            patch.object(
                actions,
                "_click_incoming_accept",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_accept,
            patch.object(
                PageNavigator,
                "_navigate_to_page",
                new_callable=AsyncMock,
            ) as mock_nav,
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock
            ) as mock_click,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "accepted"
        mock_accept.assert_awaited_once()
        mock_nav.assert_not_awaited()
        mock_click.assert_not_awaited()

    async def test_incoming_request_send_failed_when_click_fails(self, mock_page):
        """Structural accept click did not land; no locale-text guessing —
        report send_failed without navigating or clicking anything else.

        The owner holds no click-by-text helper to patch, so the claim is
        made against the page: a text fallback would have to build a
        locator, and nothing here builds one.
        """
        pre = "Eric\n\n· 2.\n\nAachen\n\nAnnehmen\nMehr\nInfo\n"
        actions = _actions(mock_page, _reads(pre))

        with (
            _patch_signals(actions, INCOMING),
            patch.object(
                actions,
                "_click_incoming_accept",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch.object(
                PageNavigator,
                "_navigate_to_page",
                new_callable=AsyncMock,
            ) as mock_nav,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "send_failed"
        mock_nav.assert_not_awaited()
        mock_page.locator.assert_not_called()

    async def test_incoming_request_send_failed_when_no_first_degree(self, mock_page):
        """Accept clicked but profile never transitions to 1st-degree."""
        pre = "Eric\n\n· 2.\n\nAachen\n\nAnnehmen\nMehr\nInfo\n"
        actions = _actions(mock_page, _reads(pre, pre, pre))

        with (
            _patch_signals(actions, INCOMING),
            patch.object(
                actions,
                "_click_incoming_accept",
                new_callable=AsyncMock,
                return_value=True,
            ),
            _no_poll_sleep(),
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "send_failed"

    async def test_incoming_request_accepted_on_settle_retry(self, mock_page):
        """The first post-click read still renders the old top card;
        the settle retry sees the 1st-degree state and reports accepted."""
        pre = "Eric\n\n· 2.\n\nAachen\n\nAnnehmen\nMehr\nInfo\n"
        post = "Eric\n\n· 1.\n\nAachen\n\nNachricht\nMehr\nInfo\n"
        actions = _actions(mock_page, _reads(pre, pre, post))

        with (
            _patch_signals(
                actions,
                INCOMING,
                INCOMING,
                _signals(recommendation=True, compose=True),
            ),
            patch.object(
                actions,
                "_click_incoming_accept",
                new_callable=AsyncMock,
                return_value=True,
            ),
            _no_poll_sleep() as mock_sleep,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "accepted"
        mock_sleep.assert_awaited_once()

    async def test_returns_unavailable_when_no_top_card(self, mock_page):
        """No top card at all → connect_unavailable, nothing clicked."""
        text = "Public Figure\n\n· 3rd+\n\nCEO\n\nFollow\nMore\nAbout\n"
        actions = _actions(mock_page, _reads(text))

        with (
            _patch_signals(actions, _signals(top_card=False, menu=False)),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch.object(
                actions, "_click_connect", new_callable=AsyncMock
            ) as mock_click,
        ):
            result = await actions.connect_with_person("testuser")

        assert result["status"] == "connect_unavailable"
        assert (
            "Could not determine this profile's connection state" in result["message"]
        )
        mock_click.assert_not_awaited()

    async def test_returns_unavailable_on_empty_page(self, mock_page):
        actions = _actions(mock_page, _reads(""))

        result = await actions.connect_with_person("testuser")

        assert result["status"] == "unavailable"

    async def test_normalizes_before_its_own_downstream_use(self, mock_page):
        """The traversal case cannot see this one.

        The person workflow normalizes too, so removing this workflow's own
        call still raises on "../../feed". A full URL is what separates
        them: the read would succeed while the sent-list lookup and the
        action-signal selectors kept receiving the URL where they expect
        the vanity.
        """
        read = _reads("text")
        actions = _actions(mock_page, read)
        seen: list[str] = []

        with (
            patch.object(
                actions,
                "_read_action_signals",
                new_callable=AsyncMock,
                side_effect=lambda username: seen.append(username) or UNREADABLE_MENU,
            ),
            patch.object(
                actions,
                "_invitation_in_sent_list",
                new_callable=AsyncMock,
                side_effect=lambda username: seen.append(username) or False,
            ),
        ):
            await actions.connect_with_person(
                "https://de.linkedin.com/in/williamhgates"
            )

        assert seen == ["williamhgates", "williamhgates"]
        read.assert_awaited_once_with("williamhgates")


class TestSignalRead:
    """What ``_read_action_signals`` does around the program it runs."""

    async def test_maps_the_program_answer_and_closes_an_opened_menu(self, mock_page):
        mock_page.evaluate = AsyncMock(
            return_value={
                "topCard": True,
                "editIntro": False,
                "pendingItem": True,
                "connectItem": False,
                "menuRead": True,
                "recommendationLink": False,
                "ignoreItem": False,
                "messageItemInMenu": False,
                "composeInTopCard": True,
                "moreClicked": True,
            }
        )
        mock_page.keyboard.press = AsyncMock()
        actions = _actions(mock_page)

        signals = await actions._read_action_signals("testuser")

        assert signals == _signals(pending=True, compose=True)
        mock_page.evaluate.assert_awaited_once_with(ACTION_SIGNALS_JS, "testuser")
        mock_page.keyboard.press.assert_awaited_once_with("Escape")

    async def test_leaves_the_page_alone_when_more_was_not_clicked(self, mock_page):
        mock_page.evaluate = AsyncMock(
            return_value={"topCard": True, "connectItem": True, "moreClicked": False}
        )
        mock_page.keyboard.press = AsyncMock()
        actions = _actions(mock_page)

        signals = await actions._read_action_signals("testuser")

        assert signals == _signals(connect=True, menu=False)
        mock_page.keyboard.press.assert_not_awaited()

    async def test_a_failed_probe_is_unavailable_and_still_closes_the_menu(
        self, mock_page
    ):
        mock_page.evaluate = AsyncMock(side_effect=RuntimeError("context destroyed"))
        mock_page.keyboard.press = AsyncMock()
        actions = _actions(mock_page)

        signals = await actions._read_action_signals("testuser")

        assert signals == _signals(top_card=False, menu=False)
        mock_page.keyboard.press.assert_awaited_once_with("Escape")

    async def test_no_main_reads_as_no_signals(self, mock_page):
        mock_page.evaluate = AsyncMock(return_value=None)
        actions = _actions(mock_page)

        signals = await actions._read_action_signals("testuser")

        assert signals == _signals(top_card=False, menu=False)


class TestConnectClick:
    """``_click_connect`` must not leave a menu open, nor close a dialog."""

    @pytest.mark.parametrize(
        ("answer", "clicked", "escaped"),
        [
            ({"clicked": True, "menuOpened": True}, True, False),
            ({"clicked": False, "menuOpened": True}, False, True),
            ({"clicked": False, "menuOpened": False}, False, False),
            (None, False, False),
        ],
        ids=["clicked-in-menu", "menu-without-connect", "nothing-opened", "no-main"],
    )
    async def test_escape_only_closes_a_menu_it_left_open(
        self, mock_page, answer, clicked, escaped
    ):
        # Escape after a landed click would dismiss the invite dialog the
        # click just opened.
        mock_page.evaluate = AsyncMock(return_value=answer)
        mock_page.keyboard.press = AsyncMock()
        actions = _actions(mock_page)

        assert await actions._click_connect() is clicked
        mock_page.evaluate.assert_awaited_once_with(CLICK_CONNECT_JS)
        assert mock_page.keyboard.press.await_count == (1 if escaped else 0)

    async def test_a_script_error_clicks_nothing(self, mock_page):
        mock_page.evaluate = AsyncMock(side_effect=RuntimeError("detached"))
        actions = _actions(mock_page)

        assert await actions._click_connect() is False


class TestInviteDialog:
    async def test_premium_upsell_message_reads_linkedin_dialog_text(self, mock_page):
        """Premium upsell detection returns LinkedIn's raw dialog text."""
        actions = _actions(mock_page)
        premium_link = MagicMock()
        premium_link.wait_for = AsyncMock(return_value=None)
        premium_link.is_visible = AsyncMock(return_value=True)
        premium_link.inner_text = AsyncMock(return_value="fallback")
        premium_link.first = premium_link
        mock_page.locator.return_value = premium_link
        mock_page.evaluate = AsyncMock(return_value=PREMIUM_MESSAGE)

        result = await actions._get_premium_upsell_message(timeout=1234)

        assert result == PREMIUM_MESSAGE
        mock_page.locator.assert_called_once_with(
            'dialog[open] a[href*="/premium/"], [role="dialog"] a[href*="/premium/"]'
        )
        premium_link.wait_for.assert_awaited_once_with(state="visible", timeout=1234)

    async def test_reports_premium_after_add_note(self, mock_page):
        """Add-note Premium upsell is a note-limit block, not no-dialog."""
        actions = _actions(mock_page)
        textarea = MagicMock()
        textarea.count = AsyncMock(return_value=0)
        textarea.first = textarea
        textarea.wait_for = AsyncMock(
            side_effect=PlaywrightTimeoutError("textarea timeout")
        )
        buttons = MagicMock()
        _scope_dialog(mock_page, buttons=buttons, textarea=textarea)

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_click_note_control",
                new_callable=AsyncMock,
                return_value=(True, "listing"),
            ) as mock_note_control,
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=PREMIUM_MESSAGE,
            ) as mock_message,
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
        ):
            result = await actions._submit_invite_dialog("Hello")

        assert result == (False, False, PREMIUM_MESSAGE, DIALOG_TEXT, None)
        mock_note_control.assert_awaited_once()
        textarea.wait_for.assert_awaited_once_with(state="visible", timeout=3000)
        mock_message.assert_awaited_once()
        mock_dismiss.assert_awaited_once()

    async def test_note_sent_despite_premium_banner_when_textarea_appears(
        self, mock_page
    ):
        """A Premium nudge banner alongside a live textarea is not a block.

        LinkedIn renders the "N personalized invitations remaining" /
        Activate Premium banner on this step as a persistent upsell nudge,
        not only when the free quota is truly exhausted, and it can still be
        in the DOM for a moment right after a successful Send, before it
        unmounts with the closing dialog. The regression this guards: an
        earlier version bailed the instant that banner was detectable —
        either the moment the textarea appeared, or the moment Send
        succeeded — silently dropping the note on every single send that
        rendered it, independent of actual remaining quota.

        ``_get_premium_upsell_message`` is mocked to always return a message
        (a banner that is genuinely detectable start to finish), so a
        version that still gates either check on banner presence alone
        fails this test; only gating on textarea absence / dialog staying
        open lets it pass.
        """
        actions = _actions(mock_page)
        textarea = MagicMock()
        textarea.count = AsyncMock(return_value=0)
        textarea.first = textarea
        # Textarea mounts successfully, and afterwards the dialog closes on
        # schedule after Send — both are plain "did not time out" waits, and
        # the Premium banner is present in the DOM throughout regardless.
        textarea.wait_for = AsyncMock(return_value=None)
        buttons = MagicMock()
        _scope_dialog(mock_page, buttons=buttons, textarea=textarea)

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_click_note_control",
                new_callable=AsyncMock,
                return_value=(True, "listing"),
            ),
            patch.object(
                actions, "_dialog_is_closed", new_callable=AsyncMock, return_value=True
            ),
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_fill_note_editor",
                new_callable=AsyncMock,
                return_value=True,
            ) as mock_fill,
            patch.object(
                actions,
                "_click_dialog_primary_button",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(actions, "_dismiss_dialog", new_callable=AsyncMock),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=PREMIUM_MESSAGE,
            ) as mock_message,
        ):
            result = await actions._submit_invite_dialog("Hello")

        # Proves the reveal-step bail is gone: the code must reach the fill
        # call rather than returning the instant the banner is detectable.
        mock_fill.assert_awaited_once_with("Hello")
        assert result == (True, True, None, DIALOG_TEXT, None)
        # Neither the reveal-step check nor the post-submit check calls
        # _get_premium_upsell_message on this path: the textarea appeared
        # (skips the reveal-step gate) and the dialog closed on schedule
        # (skips the post-submit gate). A version that still gates either
        # check on banner presence alone would call this and return a
        # blocked result instead of (True, True, None, ...) above.
        mock_message.assert_not_called()

    @pytest.mark.parametrize(
        "recount",
        [1, RuntimeError("count failed")],
        ids=["textarea-mounted", "recount-failed"],
    )
    async def test_failed_fill_beside_a_mounted_textarea_is_not_a_note_limit(
        self, mock_page, recount
    ):
        """A fill that fails while the textarea may still be there sends nothing.

        The Premium nudge banner is detectable throughout, so reading it
        after any failed fill reported ``custom_note_limit_reached`` for an
        account with quota left (observed live: the dialog said three
        personalized invitations remained). A recount that fails proves no
        absence, so it reports no quota either.
        """
        actions = _actions(mock_page)
        textarea = MagicMock()
        textarea.count = AsyncMock(side_effect=[1, recount])
        buttons = MagicMock()
        buttons.count = AsyncMock(return_value=2)
        _scope_dialog(mock_page, buttons=buttons, textarea=textarea)

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_fill_note_editor",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=PREMIUM_MESSAGE,
            ),
            patch.object(
                actions, "_click_dialog_primary_button", new_callable=AsyncMock
            ) as mock_send,
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
        ):
            result = await actions._submit_invite_dialog("Hello")

        assert result == (False, False, None, DIALOG_TEXT, None)
        mock_send.assert_not_called()
        mock_dismiss.assert_awaited_once()

    async def test_failed_fill_after_the_upsell_replaced_the_textarea(self, mock_page):
        """The upsell taking the textarea's place is still a note limit."""
        actions = _actions(mock_page)
        textarea = MagicMock()
        # Mounted when the dialog opens, gone once the fill has failed.
        textarea.count = AsyncMock(side_effect=[1, 0])
        buttons = MagicMock()
        buttons.count = AsyncMock(return_value=2)
        _scope_dialog(mock_page, buttons=buttons, textarea=textarea)

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_fill_note_editor",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=PREMIUM_MESSAGE,
            ),
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
        ):
            result = await actions._submit_invite_dialog("Hello")

        assert result == (False, False, PREMIUM_MESSAGE, DIALOG_TEXT, None)
        mock_dismiss.assert_awaited_once()

    async def test_failed_fill_beside_a_hidden_textarea_is_a_note_limit(
        self, mock_page
    ):
        """A textarea the upsell left mounted but hidden is no note field."""
        actions = _actions(mock_page)
        mounted = MagicMock()
        mounted.count = AsyncMock(return_value=1)
        shown = MagicMock()
        shown.count = AsyncMock(return_value=0)
        buttons = MagicMock()
        buttons.count = AsyncMock(return_value=2)
        dialog = _scope_dialog(mock_page, buttons=buttons, textarea=mounted)
        dialog.locator = MagicMock(
            side_effect=lambda selector: shown if "visible" in selector else mounted
        )

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_fill_note_editor",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=PREMIUM_MESSAGE,
            ),
            patch.object(actions, "_dismiss_dialog", new_callable=AsyncMock),
        ):
            result = await actions._submit_invite_dialog("Hello")

        assert result == (False, False, PREMIUM_MESSAGE, DIALOG_TEXT, None)

    async def test_reports_premium_after_send_click_failure(self, mock_page):
        """Premium upsell intercepting the Send click is a note-limit block.

        When LinkedIn swaps the invite dialog for the Premium upsell at the
        moment of submit, the original primary button is detached or pointer-
        event covered, so ``_click_dialog_primary_button`` and the keyboard
        fallback both fail. Without the post-click upsell probe the caller
        would dismiss the dialog and report ``connect_unavailable`` even
        though LinkedIn's raw quota message is sitting in the visible modal.
        """
        actions = _actions(mock_page)

        # Textarea already exposed so the reveal/fill branch succeeds and the
        # test focuses on the post-submit failure path.
        textarea = MagicMock()
        textarea.count = AsyncMock(return_value=1)
        textarea.first = textarea
        textarea.fill = AsyncMock()

        buttons = MagicMock()
        primary_button = MagicMock()
        primary_button.focus = AsyncMock()
        _scope_dialog(mock_page, buttons=buttons, textarea=textarea)
        mock_page.keyboard = MagicMock()
        mock_page.keyboard.press = AsyncMock()

        message = "You're out of free custom notes. Bypass the limit with Premium..."

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_dialog_is_closed",
                new_callable=AsyncMock,
                # Still open after the keyboard fallback, so sent stays False.
                return_value=False,
            ) as mock_closed,
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_fill_note_editor",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions,
                "_primary_button",
                new_callable=AsyncMock,
                return_value=primary_button,
            ),
            patch.object(
                actions,
                "_click_dialog_primary_button",
                new_callable=AsyncMock,
                return_value=False,
            ),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=message,
            ) as mock_message,
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
        ):
            result = await actions._submit_invite_dialog("Hello")

        assert result == (False, False, message, DIALOG_TEXT, None)
        primary_button.focus.assert_awaited_once()
        mock_page.keyboard.press.assert_awaited_once_with("Enter")
        mock_closed.assert_awaited_once_with(timeout=2000)
        mock_message.assert_awaited_once()
        mock_dismiss.assert_awaited_once()

    async def test_reports_premium_after_an_accepted_send_click(self, mock_page):
        """A Send click that succeeds is not yet a note that was delivered.

        LinkedIn accepts the click and then swaps the invite dialog for the
        quota upsell modal, which matches the same dialog selector as the
        invite dialog it replaced — so the close-wait genuinely times out
        rather than resolving, and that timeout is the real, structural
        signal (no label text read) that distinguishes this from a benign
        nudge banner that closes with the dialog on a real send. Reporting
        this as a send would tell the caller a note reached a member who
        never got one, and the two earlier upsell probes cannot see it: both
        sit on failure paths.
        """
        actions = _actions(mock_page)

        textarea = MagicMock()
        textarea.count = AsyncMock(return_value=1)
        textarea.first = textarea
        textarea.fill = AsyncMock()
        _scope_dialog(mock_page, buttons=MagicMock(), textarea=textarea)

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_dialog_is_closed",
                new_callable=AsyncMock,
                # The close wait times out: the upsell modal that replaced
                # the invite dialog still matches _DIALOG_SELECTOR, so it
                # never goes away.
                return_value=False,
            ) as mock_closed,
            patch.object(
                actions,
                "_dialog_text",
                new_callable=AsyncMock,
                return_value=DIALOG_TEXT,
            ),
            patch.object(
                actions,
                "_fill_note_editor",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions,
                "_click_dialog_primary_button",
                new_callable=AsyncMock,
                return_value=True,
            ),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=PREMIUM_MESSAGE,
            ) as mock_message,
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
        ):
            result = await actions._submit_invite_dialog("Hello")

        assert result == (False, False, PREMIUM_MESSAGE, DIALOG_TEXT, None)
        mock_message.assert_awaited_once()
        mock_dismiss.assert_awaited_once()
        # The close wait is what proves this is the blocked path: it is
        # attempted and answers "still open", which is the real signal
        # gating the premium check below it.
        mock_closed.assert_awaited_once_with(timeout=5000)

    async def test_the_quota_probe_touches_nothing_without_a_modal(self, mock_page):
        """Open dialogs that are all chat windows are no dialog to probe.

        ``btn_count - 2`` on a chat window's controls is not "Add a note";
        the probe answers nothing and builds no locator at all.
        """
        actions = _actions(mock_page)
        button = MagicMock()
        button.click = AsyncMock()
        buttons = MagicMock()
        buttons.count = AsyncMock(return_value=3)
        buttons.nth = MagicMock(return_value=button)
        textarea = MagicMock()
        textarea.count = AsyncMock(return_value=0)
        _scope_dialog(mock_page, buttons=buttons, textarea=textarea)
        _modal_at(mock_page, -1)

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(
                actions,
                "_get_premium_upsell_message",
                new_callable=AsyncMock,
                return_value=None,
            ),
            patch.object(
                actions, "_dismiss_dialog", new_callable=AsyncMock
            ) as mock_dismiss,
        ):
            assert await actions._probe_invite_note_limit() is None

        button.click.assert_not_awaited()
        mock_page.locator.assert_not_called()
        mock_dismiss.assert_not_awaited()

    async def test_submit_touches_nothing_without_a_modal(self, mock_page):
        """The open gate passed but no dialog is centred: nothing is clicked.

        The last button across all dialogs was a chat window's "Open send
        options" when this was measured, one index from its Send. A
        submit that fell back to any dialog would press it; this one reports
        no dialog, which the connect path turns into ``dialog_not_found``.
        """
        actions = _actions(mock_page)
        button = MagicMock()
        button.click = AsyncMock()
        button.focus = AsyncMock()
        buttons = MagicMock()
        buttons.count = AsyncMock(return_value=2)
        buttons.nth = MagicMock(return_value=button)
        textarea = MagicMock()
        textarea.count = AsyncMock(return_value=1)
        textarea.first = textarea
        textarea.fill = AsyncMock()
        _scope_dialog(mock_page, buttons=buttons, textarea=textarea)
        _modal_at(mock_page, -1)
        mock_page.keyboard = MagicMock()
        mock_page.keyboard.press = AsyncMock()

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=READY
            ),
            patch.object(actions, "_dismiss_dialog", new_callable=AsyncMock),
        ):
            result = await actions._submit_invite_dialog("Hello")

        assert result == (False, False, None, None, None)
        button.click.assert_not_awaited()
        button.focus.assert_not_awaited()
        textarea.fill.assert_not_awaited()
        mock_page.keyboard.press.assert_not_awaited()
        mock_page.locator.assert_not_called()

    async def test_returns_no_dialog_text_when_no_dialog_opened(self, mock_page):
        """``None`` for the text, not ``""``: the caller splits on it.

        An empty string is a dialog that opened and said nothing; ``None``
        is no dialog, which the connect path reports as ``dialog_not_found``
        rather than ``connect_unavailable``.
        """
        actions = _actions(mock_page)

        with (
            patch.object(
                actions, "_ready_dialog", new_callable=AsyncMock, return_value=None
            ),
            patch.object(actions, "_dialog_text", new_callable=AsyncMock) as mock_text,
        ):
            result = await actions._submit_invite_dialog(None)

        assert result == (False, False, None, None, None)
        mock_text.assert_not_awaited()

    async def test_dialog_text_reads_the_open_dialog_and_collapses_whitespace(
        self, mock_page
    ):
        actions = _actions(mock_page)
        dialog = MagicMock()
        dialog.inner_text = AsyncMock(
            return_value="  Invite Jane\n\nto connect \n Send without a note  "
        )
        dialogs = MagicMock(spec=["nth"])
        dialogs.nth = MagicMock(return_value=dialog)
        mock_page.locator.return_value = dialogs
        _modal_at(mock_page, 0)

        text = await actions._dialog_text()

        assert text == "Invite Jane to connect Send without a note"
        mock_page.locator.assert_called_once_with(_DIALOG_SELECTOR)
        dialogs.nth.assert_called_once_with(0)
        dialog.inner_text.assert_awaited_once_with(timeout=2000)

    async def test_dialog_text_is_empty_when_the_read_fails(self, mock_page):
        actions = _actions(mock_page)
        dialog = MagicMock()
        dialog.inner_text = AsyncMock(side_effect=PlaywrightTimeoutError("gone"))
        mock_page.locator.return_value.nth = MagicMock(return_value=dialog)
        _modal_at(mock_page, 0)

        assert await actions._dialog_text() == ""
        dialog.inner_text.assert_awaited_once()

    async def test_dialog_text_is_empty_when_no_modal_is_open(self, mock_page):
        """A chat window's text is not the invite dialog's."""
        actions = _actions(mock_page)
        _modal_at(mock_page, -1)

        assert await actions._dialog_text() == ""
        mock_page.locator.assert_not_called()


class TestInviteDialogScope:
    """Which dialog the controls are read from: the centred one, by index.

    Open messaging-overlay chat windows are ``role="dialog"`` too and outlive
    a navigation, so "the dialog" is never simply the first one, and with no
    centred one there is no dialog at all: a fallback to the first would
    hand out a chat window. The JS that picks the index runs only in
    ``tests/test_action_signals_dom.py``; here it is a mock and what is held
    is how its answer is spent.
    """

    async def test_picks_the_dialog_at_the_measured_index(self, mock_page):
        actions = _actions(mock_page)
        dialogs = mock_page.locator.return_value
        _modal_at(mock_page, 2)

        dialog = await actions._invite_dialog()

        assert dialog is dialogs.nth.return_value
        dialogs.nth.assert_called_once_with(2)
        mock_page.locator.assert_called_once_with(_DIALOG_SELECTOR)
        mock_page.evaluate.assert_awaited_once_with(_MODAL_DIALOG_INDEX_JS)

    async def test_is_none_when_no_dialog_is_centred(self, mock_page):
        actions = _actions(mock_page)
        _modal_at(mock_page, -1)

        assert await actions._invite_dialog() is None
        mock_page.locator.assert_not_called()

    async def test_is_none_when_the_script_raises(self, mock_page):
        actions = _actions(mock_page)
        mock_page.evaluate = AsyncMock(side_effect=RuntimeError("context destroyed"))

        assert await actions._invite_dialog() is None
        mock_page.locator.assert_not_called()

    async def test_the_controls_answer_nothing_without_a_modal(self, mock_page):
        """Click, fill and read all fail closed rather than reach a chat window."""
        actions = _actions(mock_page)
        _modal_at(mock_page, -1)

        assert await actions._click_dialog_primary_button() is False
        assert await actions._fill_note_editor("Hello") is False
        mock_page.locator.assert_not_called()

    async def test_a_dialog_without_a_send_button_is_never_clicked(self, mock_page):
        """No marked primary (none, or only a close control): raise, click nothing."""
        actions = _actions(mock_page)
        buttons = MagicMock()
        buttons.click = AsyncMock()
        _scope_dialog(mock_page, buttons=buttons, textarea=MagicMock())

        with (
            patch.object(
                actions, "_primary_button", new_callable=AsyncMock, return_value=None
            ),
            pytest.raises(_DialogNotReady, match="no Send button"),
        ):
            await actions._click_dialog_primary_button()

        buttons.click.assert_not_called()


class TestModalPolling:
    """The open/closed waits poll the modal index; nothing else is consulted.

    ``asyncio.sleep`` is a mock throughout, so a case that reaches it has
    polled once and would have waited; the count of them is the number of
    misses each case allows.
    """

    async def test_ready_waits_for_the_modal_to_stop_changing(self, mock_page):
        """The first read is never acted on: it can be a shell still filling.

        Measured live: the modal mounted around a live region alone and its
        controls arrived later, so a read that changes restarts the count.
        """
        actions = _actions(mock_page)
        filling = _InviteDialog(
            index=0, buttons=1, textareas=0, email_input=False, text="Connect"
        )
        full = _InviteDialog(
            index=0,
            buttons=2,
            textareas=0,
            email_input=False,
            text="Connect note",
            actionable=2,
        )

        with (
            patch.object(
                actions,
                "_dialog_snapshot",
                new_callable=AsyncMock,
                side_effect=[None, filling, full, full, full],
            ) as mock_snapshot,
            _no_poll_sleep() as mock_sleep,
        ):
            assert await actions._ready_dialog(timeout=60000) == full

        assert mock_snapshot.await_count == 5
        assert mock_sleep.await_args_list == [((0.25,), {})] * 4

    async def test_ready_never_accepts_the_empty_shell(self, mock_page):
        """The shell the modal mounts as is settled but not the invite.

        Measured 2026-12-03: its only control was the icon-only close button
        and its text the notifications counter. Accepted as ready, its X was
        clicked as the Send and the invite went nowhere.
        """
        actions = _actions(mock_page)
        shell = _InviteDialog(
            index=0,
            buttons=1,
            textareas=0,
            email_input=False,
            text="0 notifications",
            actionable=0,
            send=False,
        )
        loop = MagicMock()
        loop.time = MagicMock(side_effect=[0.0] + [0.0] * 5 + [99.0])

        with (
            patch.object(
                actions, "_dialog_snapshot", new_callable=AsyncMock, return_value=shell
            ) as mock_snapshot,
            patch(
                "linkedin_mcp_server.scraping.connection_actions.asyncio"
                ".get_running_loop",
                return_value=loop,
            ),
            _no_poll_sleep(),
        ):
            assert await actions._ready_dialog(timeout=10000) is None

        assert mock_snapshot.await_count == 6

    @pytest.mark.parametrize(
        ("text", "actionable", "send", "rendered"),
        [
            ("Add a note to your invitation?", 1, True, True),
            ("Add a note to your invitation?", 2, False, True),
            ("Add a note to your invitation?", 1, False, False),
            ("0 notifications", 2, True, False),
            ("", 2, True, False),
        ],
        ids=["send-named", "two-buttons", "one-unnamed", "counter-only", "no-text"],
    )
    def test_rendered_needs_text_and_a_send(self, text, actionable, send, rendered):
        dialog = _InviteDialog(
            index=0,
            buttons=actionable + 1,
            textareas=0,
            email_input=False,
            text=text,
            actionable=actionable,
            send=send,
        )

        assert dialog.rendered is rendered

    async def test_ready_gives_up_on_a_modal_that_never_settles(self, mock_page):
        actions = _actions(mock_page)
        reads = [
            _InviteDialog(
                index=0, buttons=2, textareas=0, email_input=False, text=str(n)
            )
            for n in range(3)
        ]
        loop = MagicMock()
        loop.time = MagicMock(side_effect=[0.0, 0.0, 0.0, 99.0])

        with (
            patch.object(
                actions, "_dialog_snapshot", new_callable=AsyncMock, side_effect=reads
            ),
            patch(
                "linkedin_mcp_server.scraping.connection_actions.asyncio"
                ".get_running_loop",
                return_value=loop,
            ),
            _no_poll_sleep(),
        ):
            assert await actions._ready_dialog(timeout=1000) is None

    async def test_ready_gives_up_at_the_deadline(self, mock_page):
        """A zero budget is one read; a loop that ignored the deadline would
        reach the sleep, which here refuses."""
        actions = _actions(mock_page)

        with (
            patch.object(
                actions, "_dialog_snapshot", new_callable=AsyncMock, return_value=None
            ) as mock_snapshot,
            _no_poll_sleep() as mock_sleep,
        ):
            mock_sleep.side_effect = AssertionError("polled past the deadline")
            assert await actions._ready_dialog(timeout=0) is None

        mock_snapshot.assert_awaited_once()

    async def test_snapshot_reads_the_script_answer(self, mock_page):
        actions = _actions(mock_page)
        mock_page.evaluate = AsyncMock(
            return_value={
                "index": 1,
                "buttons": 2,
                "textareas": 0,
                "emailInput": True,
                "text": "x",
                "actionable": 1,
                "send": True,
            }
        )

        assert await actions._dialog_snapshot() == _InviteDialog(
            index=1,
            buttons=2,
            textareas=0,
            email_input=True,
            text="x",
            actionable=1,
            send=True,
        )
        mock_page.evaluate.assert_awaited_once_with(_INVITE_DIALOG_SNAPSHOT_JS)

        mock_page.evaluate = AsyncMock(return_value=None)
        assert await actions._dialog_snapshot() is None

    async def test_closed_waits_through_a_lingering_modal(self, mock_page):
        actions = _actions(mock_page)

        with (
            patch.object(
                actions,
                "_modal_index",
                new_callable=AsyncMock,
                side_effect=[0, 0, -1],
            ) as mock_index,
            _no_poll_sleep() as mock_sleep,
        ):
            assert await actions._dialog_is_closed(timeout=60000) is True

        assert mock_index.await_count == 3
        assert mock_sleep.await_count == 2

    async def test_closed_gives_up_at_the_deadline(self, mock_page):
        actions = _actions(mock_page)

        with (
            patch.object(
                actions, "_modal_index", new_callable=AsyncMock, return_value=0
            ) as mock_index,
            _no_poll_sleep() as mock_sleep,
        ):
            mock_sleep.side_effect = AssertionError("polled past the deadline")
            assert await actions._dialog_is_closed(timeout=0) is False

        mock_index.assert_awaited_once()

    async def test_index_is_minus_one_when_the_script_answers_nothing_usable(
        self, mock_page
    ):
        """The page double's default answer is a dict, which is no index."""
        actions = _actions(mock_page)

        assert await actions._modal_index() == -1

    async def test_dismiss_presses_escape_then_waits_for_the_modal_to_go(
        self, mock_page
    ):
        actions = _actions(mock_page)
        mock_page.keyboard = MagicMock()
        mock_page.keyboard.press = AsyncMock()

        with patch.object(
            actions, "_dialog_is_closed", new_callable=AsyncMock, return_value=False
        ) as mock_closed:
            await actions._dismiss_dialog()

        mock_page.keyboard.press.assert_awaited_once_with("Escape")
        mock_closed.assert_awaited_once_with(timeout=3000)


class TestInvitationInSentList:
    """The sent-invitations check: one navigation, a polled script, no text.

    ``asyncio.sleep`` is replaced throughout: the settle before navigating
    and the pause between polls are cadence, and the count of them is what
    each case pins.
    """

    SENT_URL = "https://www.linkedin.com/mynetwork/invitation-manager/sent/"
    ROWS_SELECTOR = 'main a[href*="/in/"]'

    def _rows(self, mock_page) -> MagicMock:
        rows = MagicMock()
        rows.first = rows
        rows.wait_for = AsyncMock()
        mock_page.locator.return_value = rows
        return rows

    def _no_sleep(self):
        return patch(
            "linkedin_mcp_server.scraping.connection_actions.asyncio.sleep",
            new_callable=AsyncMock,
        )

    async def test_navigates_to_the_sent_list_and_returns_the_script_answer(
        self, mock_page
    ):
        actions = _actions(mock_page)
        rows = self._rows(mock_page)
        mock_page.evaluate = AsyncMock(return_value=True)

        with (
            patch.object(
                PageNavigator, "_navigate_to_page", new_callable=AsyncMock
            ) as mock_nav,
            self._no_sleep() as mock_sleep,
        ):
            found = await actions._invitation_in_sent_list("testuser")

        assert found is True
        mock_nav.assert_awaited_once_with(self.SENT_URL)
        mock_page.locator.assert_called_once_with(self.ROWS_SELECTOR)
        rows.wait_for.assert_awaited_once_with(timeout=10000)
        mock_page.evaluate.assert_awaited_once_with(_SENT_LIST_HAS_USER_JS, "testuser")
        # One settle before leaving the profile page, none after a hit.
        assert mock_sleep.await_count == 1

    async def test_returns_true_on_a_later_poll(self, mock_page):
        """The list renders late; the third read is the one that lands."""
        actions = _actions(mock_page)
        self._rows(mock_page)
        mock_page.evaluate = AsyncMock(side_effect=[False, False, True])

        with (
            patch.object(PageNavigator, "_navigate_to_page", new_callable=AsyncMock),
            self._no_sleep() as mock_sleep,
        ):
            assert await actions._invitation_in_sent_list("testuser") is True

        assert mock_page.evaluate.await_count == 3
        # The settle, then one pause after each of the two misses.
        assert mock_sleep.await_count == 3

    async def test_returns_false_when_the_user_is_not_listed(self, mock_page):
        """Four misses are the whole budget; a fifth read never happens."""
        actions = _actions(mock_page)
        self._rows(mock_page)
        mock_page.evaluate = AsyncMock(return_value=False)

        with (
            patch.object(PageNavigator, "_navigate_to_page", new_callable=AsyncMock),
            self._no_sleep() as mock_sleep,
        ):
            assert await actions._invitation_in_sent_list("testuser") is False

        assert mock_page.evaluate.await_count == 4
        assert mock_sleep.await_count == 5

    async def test_returns_false_when_the_script_raises(self, mock_page):
        """An unreadable list is not evidence the invite went out, and is
        not retried either."""
        actions = _actions(mock_page)
        self._rows(mock_page)
        mock_page.evaluate = AsyncMock(side_effect=RuntimeError("context destroyed"))

        with (
            patch.object(PageNavigator, "_navigate_to_page", new_callable=AsyncMock),
            self._no_sleep(),
        ):
            assert await actions._invitation_in_sent_list("testuser") is False

        mock_page.evaluate.assert_awaited_once()

    async def test_still_evaluates_when_no_row_renders_in_time(self, mock_page):
        """An empty sent list is a real answer, so the wait is not a gate."""
        actions = _actions(mock_page)
        rows = self._rows(mock_page)
        rows.wait_for = AsyncMock(side_effect=PlaywrightTimeoutError("no rows"))
        mock_page.evaluate = AsyncMock(return_value=True)

        with (
            patch.object(PageNavigator, "_navigate_to_page", new_callable=AsyncMock),
            self._no_sleep(),
        ):
            assert await actions._invitation_in_sent_list("testuser") is True

        rows.wait_for.assert_awaited_once_with(timeout=10000)
        mock_page.evaluate.assert_awaited_once()
