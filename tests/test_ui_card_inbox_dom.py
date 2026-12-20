"""Browser-DOM test for the card's conversation list.

The card is loaded as its own page and handed a tool result the way a host
would. Requests other than the card are aborted, so nothing reaches LinkedIn.
Skipped when chromium is not installed. The data is synthetic: these tests
are claims about the card, not about LinkedIn.
"""

from __future__ import annotations

from typing import Any

import pytest
from patchright.async_api import async_playwright

from linkedin_mcp_server.ui import card_html

pytestmark = [
    pytest.mark.browser_dom,
    pytest.mark.xdist_group("browser_runtime"),
]

CARD_URL = "https://card.invalid/"

UNIFIED = {
    "url": "https://www.linkedin.com/messaging/",
    "sections": {"inbox": "linkedin | Ann Fake | unread | hello\nmore"},
    "conversations": [
        {
            "source": "linkedin",
            "id": "t-ann-li",
            "participants": [
                {"name": "Ann Fake", "memberId": 11, "profileId": "ACoAAA"}
            ],
            "lastActivityAt": "2026-12-19T10:00:00Z",
            "unread": True,
            "preview": "Hello from LinkedIn",
        },
        {
            "source": "sales_navigator",
            "id": "t-bob-sn",
            "participants": [{"name": "Bob Fake", "memberId": 22, "leadId": "ACwB"}],
            "lastActivityAt": "2026-12-18T10:00:00Z",
            "unread": False,
            "preview": "Bob's note",
        },
        {
            "source": "sales_navigator",
            "id": "t-ann-sn",
            "participants": [{"name": "Ann Fake", "memberId": 11, "leadId": "ACwA"}],
            "lastActivityAt": "2026-12-17T10:00:00Z",
            "unread": False,
            "preview": "Ann on Sales Navigator",
        },
        {
            "source": "linkedin",
            "id": "t-nobody",
            "participants": [],
            "lastActivityAt": None,
            "unread": False,
            "preview": None,
            "participantsUnconfirmed": True,
        },
    ],
    "people": [
        {
            "memberId": 22,
            "name": "Bob Fake",
            "sources": ["sales_navigator"],
            "conversations": [{"source": "sales_navigator", "id": "t-bob-sn"}],
        },
        {
            "memberId": 11,
            "name": "Ann Fake",
            "sources": ["linkedin", "sales_navigator"],
            "conversations": [
                {"source": "linkedin", "id": "t-ann-li"},
                {"source": "sales_navigator", "id": "t-ann-sn"},
            ],
        },
    ],
    "section_errors": {
        "sales_navigator.inbox": {
            "error_type": "page_limit",
            "error_message": "The inbox stopped scrolling.",
        }
    },
}


@pytest.fixture
async def card_page():
    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch(channel="chromium", headless=True)
            page = await (await browser.new_context(locale="en-US")).new_page()
        except Exception as exc:  # browser binary missing
            pytest.skip(f"chromium unavailable: {exc}")
        try:
            yield page
        finally:
            await browser.close()


async def _render(page: Any, result: dict[str, Any]) -> None:
    async def handle(route: Any) -> None:
        if route.request.url == CARD_URL:
            await route.fulfill(content_type="text/html", body=card_html())
        else:
            await route.abort()

    await page.route("**/*", handle)
    await page.goto(CARD_URL)
    # The card is its own parent here, so a message it posts to itself is
    # one from its host.
    await page.evaluate(
        """result => window.postMessage({jsonrpc: "2.0",
            method: "ui/notifications/tool-result",
            params: {structuredContent: result}}, "*")""",
        result,
    )
    await page.wait_for_selector("h1:not(:empty)")


async def _rows(page: Any) -> list[str]:
    return await page.locator(".conv .who").all_inner_texts()


async def test_unified_rows_keep_their_order_and_markers(card_page):
    await _render(card_page, UNIFIED)

    assert await card_page.inner_text("h1") == "Inbox"
    assert await card_page.inner_text("p.count") == "4 conversations"
    assert await _rows(card_page) == ["Ann Fake", "Bob Fake", "Ann Fake", "?"]
    convs = card_page.locator(".conv")
    assert await convs.evaluate_all(
        "nodes => nodes.map(n => n.querySelector('.dot') !== null)"
    ) == [True, False, False, False]
    assert await convs.evaluate_all(
        "nodes => nodes.map(n => n.querySelector('.badge.both') !== null)"
    ) == [True, False, True, False]
    assert await card_page.locator(".conv .badge.source").all_inner_texts() == [
        "LinkedIn",
        "Sales Navigator",
        "Sales Navigator",
        "LinkedIn",
    ]
    assert await card_page.locator(".conv .unconfirmed").count() == 1
    assert await card_page.get_attribute(".conv .when", "title") == (
        "2026-12-19T10:00:00Z"
    )
    assert await card_page.locator("p.note").all_inner_texts() == [
        "sales navigator: inbox \u2014 page_limit: The inbox stopped scrolling."
    ]
    assert await card_page.locator("details").evaluate_all(
        "nodes => nodes.map(n => n.open)"
    ) == [False]


async def test_group_by_person_orders_people_by_newest_conversation(card_page):
    await _render(card_page, UNIFIED)

    await card_page.get_by_label("Group by person").check()

    # Ann's newest row comes first although `people` lists Bob first.
    assert await card_page.locator(".group").evaluate_all(
        "nodes => nodes.map(n => n.firstChild.textContent)"
    ) == ["Ann Fake", "Bob Fake", "Other conversations"]
    assert await card_page.locator(".group .badge.both").count() == 1
    assert await _rows(card_page) == ["Ann Fake", "Ann Fake", "Bob Fake", "?"]

    await card_page.get_by_label("Group by person").uncheck()
    assert await card_page.locator(".group").count() == 0
    assert await _rows(card_page) == ["Ann Fake", "Bob Fake", "Ann Fake", "?"]


async def test_single_inbox_rows_read_their_own_fields(card_page):
    await _render(
        card_page,
        {
            "url": "https://www.linkedin.com/sales/inbox/",
            "sections": {"inbox": "raw"},
            "conversations": [
                {
                    "id": "li-1",
                    "participants": [{"name": "Cy Fake", "memberId": 3}],
                    "lastActivityAt": "2026-12-01T08:00:00Z",
                    "read": False,
                    "preview": "LinkedIn row",
                },
                {
                    "id": "sn-1",
                    "participants": [{"name": "Di Fake", "leadId": "ACwD"}],
                    "unread": True,
                    "inmail": True,
                    "subject": "A subject",
                    "lastMessageAt": "2026-12-02T08:00:00Z",
                    "lastMessagePreview": "SN preview",
                },
                {
                    "id": "li-2",
                    "participants": [{"name": "Ed Fake"}],
                    "read": True,
                },
            ],
            "paging": {"count": 3, "more": True, "reason": "limit"},
        },
    )

    assert await card_page.inner_text("p.count") == (
        "3 conversations · more available · stopped at the requested limit"
    )
    assert await card_page.locator(".conv").evaluate_all(
        "nodes => nodes.map(n => n.querySelector('.dot') !== null)"
    ) == [True, True, False]
    assert await card_page.locator(".conv .inmail").count() == 1
    assert await card_page.locator(".conv .subject").all_inner_texts() == ["A subject"]
    assert await card_page.locator(".conv .clamp").all_inner_texts() == [
        "LinkedIn row",
        "SN preview",
    ]
    assert await card_page.locator(".conv .badge.both").count() == 0
    assert await card_page.get_by_label("Group by person").count() == 0


async def test_an_empty_inbox_says_so(card_page):
    await _render(
        card_page,
        {
            "url": "https://www.linkedin.com/messaging/",
            "sections": {},
            "conversations": [],
            "people": [],
        },
    )

    assert await card_page.inner_text("p.count") == "0 conversations"
    assert await card_page.inner_text("p.empty") == "No conversations."
    assert await card_page.locator(".conv").count() == 0
    assert await card_page.locator("table").count() == 0


async def test_markup_in_names_and_previews_stays_text(card_page):
    markup = '<img src=x onerror="window.__hit=1">'
    await _render(
        card_page,
        {
            "url": "https://www.linkedin.com/messaging/",
            "sections": {},
            "conversations": [
                {
                    "id": "x-1",
                    "participants": [{"name": markup, "memberId": 9}],
                    "read": False,
                    "preview": markup,
                }
            ],
        },
    )

    assert await _rows(card_page) == [markup]
    assert await card_page.locator(".conv .clamp").all_inner_texts() == [markup]
    assert await card_page.locator(".conv img").count() == 0
    assert await card_page.evaluate("window.__hit === undefined")
