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


ZW = "\u200b"
EXPERIENCE = """Experience

Chief Testing Officer

Acme Care Group · Full-time

Oct 2023 - Present · 3 yrs 3 mos

Faketown, North Fakeland, Fakeland · On-site

We help people live independently at home.

I own the vision and strategy of the product portfolio, from positioning to expansion in new markets, and the teams that build it. This paragraph is long enough to be cut after three lines at the width a chat gives the card, which is what the button below it is for. It keeps going so that the cut is certain.

It also covers the integration of two acquisitions.

 Product Leadership, Testing and +4 skills

VP of Product\u0020

Widgetly · Full-time

Feb 2021 - Jul 2023 · 2 yrs 6 mos

Faketown, North Fakeland, Fakeland · Hybrid

LinkedIn helped me get this job
 helped me get this job

Grew the team.

Vadeen

3 yrs 5 mos

Turnham, Fakeland

VP of Product

Full-time

Sep 2020 - Jan 2021 · 5 mos

Led the product team.

Skills: Product Leadership, +5 skills

VP of Marketing and Product

Full-time

Aug 2018 - Sep 2020 · 2 yrs 2 mos

Took on marketing.

Skills: Product Leadership, +5 skills

VP of Product Management

Sep 2017 - Aug 2018 · 1 yr

Owned the strategy.

Skills: Testing

Fakesoft

Permanent · 1 yr 2 mos

Lead Tester

Jan 2016 - Aug 2016 · 8 mos

Tester

Jul 2015 - Dec 2015 · 6 mos

Research Assistant

Fake University

Jan 2008 - Sep 2008 · 9 mos

Supported research.

Consultant

Greenfake Consulting

May 2007 - Jan 2008 · 9 mos

Load more"""
MAIN = """Jane Fake

This is a modal window.

· 1st

About

I lead products and like tests.
… more

Featured"""
POSTS = f"""Jane Fake
Followers
Feed post

Jane Fake

 • 1st

1mo •\u0020

A post about squishy toys.
… more

140
20
{ZW}
{ZW}
Feed post

Jane Fake

3mo • Edited •\u0020

Great role.
… more

Sam Shared

 • 2nd

3mo •\u0020

Follow

We are hiring!
… more

18
{ZW}
1
{ZW}"""


async def test_a_profile_renders_its_header(card_page):
    await _render(card_page, RESULT)

    assert await card_page.inner_text("h1") == "Jane Fake"
    assert await card_page.inner_text(".initials") == "JF"
    assert await card_page.inner_text(".headline") == (
        "Fake headline about testing things"
    )
    assert await card_page.inner_text(".place") == "Faketown, Fakeland"
    assert await card_page.inner_text("a.open") == "Open on LinkedIn"
    assert await card_page.locator(".stat").evaluate_all(_PARTS) == [
        "9,242 followers",
        "500+ connections",
        "564 profile views",
    ]
    assert await card_page.get_attribute(".fact a", "href") == (
        "https://www.linkedin.com/company/12345/"
    )
    assert await card_page.locator(".fact").evaluate_all(_PARTS) == [
        "Company Example Corp",
    ]


async def test_experience_is_laid_out_by_employer(card_page):
    await _render(card_page, RESULT | {"sections": {"experience": EXPERIENCE}})

    await card_page.get_by_role("button", name="Show all 6 employers").click()
    jobs = await card_page.locator(".job").evaluate_all(
        """nodes => nodes.map(n => [
            n.querySelector('.employer')?.textContent ?? null,
            [...n.querySelectorAll('.role')].map(r => [
                [...r.querySelector('.role-when').children].map(c => c.textContent),
                r.querySelector('.title').textContent,
                r.querySelector('.title').nextElementSibling?.textContent ?? null])])"""
    )
    # The employer stands above the dates: in the role's own cell, or once
    # over all the roles held there.
    assert jobs == [
        [
            None,
            [
                [
                    ["Acme Care Group", "Oct 2023 – Present", "3 yrs 3 mos"],
                    "Chief Testing Officer",
                    "Full-time",
                ]
            ],
        ],
        [
            None,
            [
                [
                    ["Widgetly", "Feb 2021 – Jul 2023", "2 yrs 6 mos"],
                    "VP of Product",
                    "Full-time",
                ]
            ],
        ],
        [
            "Vadeen3 yrs 5 mos",
            [
                [["Sep 2020 – Jan 2021", "5 mos"], "VP of Product", "Full-time"],
                [
                    ["Aug 2018 – Sep 2020", "2 yrs 2 mos"],
                    "VP of Marketing and Product",
                    "Full-time",
                ],
                [
                    ["Sep 2017 – Aug 2018", "1 yr"],
                    "VP of Product Management",
                    "Owned the strategy.",
                ],
            ],
        ],
        [
            "FakesoftPermanent, 1 yr 2 mos",
            [
                [["Jan 2016 – Aug 2016", "8 mos"], "Lead Tester", None],
                [["Jul 2015 – Dec 2015", "6 mos"], "Tester", None],
            ],
        ],
        [
            None,
            [
                [
                    ["Fake University", "Jan 2008 – Sep 2008", "9 mos"],
                    "Research Assistant",
                    "Supported research.",
                ]
            ],
        ],
        [
            None,
            [
                [
                    ["Greenfake Consulting", "May 2007 – Jan 2008", "9 mos"],
                    "Consultant",
                    None,
                ]
            ],
        ],
    ]
    first = card_page.locator(".role").first
    assert await first.locator(".where").inner_text() == (
        "Faketown, North Fakeland, Fakeland · On-site"
    )
    assert await first.locator(".skills").inner_text() == (
        "Product Leadership, Testing and 4 more"
    )
    about = await card_page.locator(".role").nth(1).locator(".long").inner_text()
    assert about == "Grew the team."


async def test_a_long_description_opens_and_closes(card_page):
    await _render(card_page, RESULT | {"sections": {"experience": EXPERIENCE}})

    # Only the one description that is really cut gets a button.
    button = card_page.locator(".long + .more")
    assert await button.count() == 1
    text = card_page.locator(".long").first
    cut = (await text.bounding_box())["height"]
    await button.click()
    assert (await text.bounding_box())["height"] > cut
    assert await button.get_attribute("aria-expanded") == "true"
    await button.click()
    assert (await text.bounding_box())["height"] == cut


async def test_experience_in_an_unknown_shape_stays_readable(card_page):
    await _render(
        card_page,
        RESULT | {"sections": {"experience": "Experience\n\nNo dates\n\nAt all"}},
    )

    assert await card_page.locator(".job").count() == 0
    assert await card_page.locator(".prose p").all_inner_texts() == [
        "No dates",
        "At all",
    ]


async def test_posts_show_text_shares_and_counts(card_page):
    await _render(card_page, RESULT | {"sections": {"posts": POSTS}})

    assert await card_page.locator(".post .age").all_inner_texts() == ["1mo", "3mo"]
    assert await card_page.locator(".post .long").all_inner_texts() == [
        "A post about squishy toys.",
        "Great role.",
    ]
    assert await card_page.locator(".post .shared").all_inner_texts() == [
        "Shared a post by Sam Shared"
    ]
    assert await card_page.locator(".post .tally").evaluate_all(_PARTS) == [
        "140 reactions 20 comments",
        "18 reactions 1 repost",
    ]


async def test_the_page_text_is_folded_and_only_about_is_lifted_out(card_page):
    await _render(card_page, RESULT | {"sections": {"main_profile": MAIN}})

    assert await card_page.locator("h2").all_inner_texts() == ["About", "Education"]
    assert await card_page.inner_text(".long") == "I lead products and like tests."
    assert await card_page.locator("details").evaluate_all(
        "nodes => nodes.map(n => n.open)"
    ) == [False]
    assert "modal window" in (await card_page.locator("details pre").text_content())


async def test_without_a_profile_the_main_section_leads(card_page):
    await _render(card_page, {k: v for k, v in RESULT.items() if k != "profile"})

    assert await card_page.inner_text("h1") == "Jane Fake"
    assert await card_page.locator(".stat").count() == 0
    assert await card_page.locator(".prose p").all_inner_texts() == [
        "Fake headline\nmore text"
    ]


async def test_a_table_leaves_out_columns_nobody_fills(card_page):
    await _render(
        card_page,
        {
            "sections": {},
            "people": [{"name": "Ann Fake", "location": "Faketown", "url": "/in/a/"}],
        },
    )

    assert await card_page.locator("th").all_inner_texts() == ["Name", "Location"]


async def test_sections_go_about_experience_education_then_the_rest(card_page):
    arrived = {
        "posts": POSTS,
        "education": "Education\n\nFake University\n\nMSc, Testing",
        "experience": EXPERIENCE,
        "main_profile": MAIN,
    }
    await _render(card_page, RESULT | {"sections": arrived})

    assert await card_page.locator("h2").all_inner_texts() == [
        "About",
        "Experience",
        "Education",
        "Posts",
    ]


async def test_the_school_follows_experience_when_only_the_header_names_it(card_page):
    await _render(card_page, RESULT | {"sections": {"experience": EXPERIENCE}})

    assert await card_page.locator("h2").all_inner_texts() == [
        "Experience",
        "Education",
    ]
    assert await card_page.locator(".section").last.locator("p").inner_text() == (
        "Fake University"
    )
