"""Browser-DOM test for the card's profile header.

The card is loaded as its own page and handed a tool result the way a host
would. Requests other than the card are aborted, so nothing reaches LinkedIn.
Skipped when chromium is not installed.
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
RESULT = {
    "url": "https://www.linkedin.com/in/jane-fake/",
    "sections": {"main_profile": "Jane Fake\nFake headline\nmore text"},
    "profile": {
        "name": "Jane Fake",
        "headline": "Fake headline about testing things",
        "location": "Faketown, Fakeland",
        "current_company": {"name": "Example Corp", "url": "/company/12345/"},
        "education": {"name": "Fake University", "url": None},
        "followers": 9242,
        "connections": {"count": 500, "exact": False},
        "analytics": {"profile_views": 564},
    },
}


# Each block's child texts, space-joined: the parts are separated by margins.
_PARTS = "nodes => nodes.map(n => [...n.children].map(c => c.textContent).join(' '))"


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


async def test_a_profile_renders_a_header_and_folds_the_sections(card_page):
    await _render(card_page, RESULT)

    assert await card_page.inner_text("h1") == "Jane Fake"
    subs = await card_page.locator("p.sub").all_inner_texts()
    assert subs == [
        "Fake headline about testing things",
        "Faketown, Fakeland",
        "Open on LinkedIn",
    ]
    stats = await card_page.locator(".stat").evaluate_all(_PARTS)
    assert stats == [
        "9,242 followers",
        "500+ connections",
        "564 profile views",
    ]
    assert await card_page.get_attribute(".aff a", "href") == (
        "https://www.linkedin.com/company/12345/"
    )
    assert await card_page.locator(".aff").evaluate_all(_PARTS) == [
        "Company Example Corp",
        "Education Fake University",
    ]
    assert await card_page.locator("details").evaluate_all(
        "nodes => nodes.map(n => n.open)"
    ) == [False]


async def test_without_a_profile_the_main_section_leads(card_page):
    await _render(card_page, {k: v for k, v in RESULT.items() if k != "profile"})

    assert await card_page.inner_text("h1") == "Jane Fake"
    assert await card_page.locator(".stat").count() == 0
    assert await card_page.locator("details").evaluate_all(
        "nodes => nodes.map(n => n.open)"
    ) == [True]
