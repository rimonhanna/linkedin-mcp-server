"""Browser-DOM test for the profile page's structured read (``PROFILE_FIELDS_JS``).

The fixture is the top card and analytics structure measured on ``/in/me/`` on
2026-12-20 with every class, image and value replaced; the names, places and
numbers are fake. Requests other than the fixture are aborted, so nothing
reaches LinkedIn. Skipped when chromium is not installed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from patchright.async_api import async_playwright

from linkedin_mcp_server.scraping.profile_fields import (
    PROFILE_FIELDS_JS,
    profile_from_snapshot,
)

pytestmark = [
    pytest.mark.browser_dom,
    pytest.mark.xdist_group("browser_runtime"),
]

PROFILE_URL = "https://www.linkedin.com/in/jane-fake/"
FIXTURE = (
    Path(__file__).parent / "fixtures" / "profile-topcard" / "own-profile.html"
).read_text(encoding="utf-8")

OTHER = (
    Path(__file__).parent / "fixtures" / "profile-topcard" / "other-profile.html"
).read_text(encoding="utf-8")
OTHER_CONTACT_ROW = (
    '<p><a href="/in/sam-sample/overlay/contact-info/">Contact info</a></p>'
)
EXPERIENCE = (
    '<section><div><a href="/company/77777/"><div><span>Chair</span></div>'
    "<div><span>Fake Foundation · Full-time</span></div></a></div></section>"
)
CONTACT_ROW = '<p><a href="/in/jane-fake/overlay/contact-info/">Contact info</a></p>'
COMPANY_BLOCK = (
    '<div role="button" tabindex="0"><div><figure aria-hidden="true" '
    'data-view-name="image"><img alt="" src="data:,"></figure><div><div><div>'
    "<p><span>Example Corp</span></p></div></div></div></div></div>"
)
SCHOOL_BLOCK = COMPANY_BLOCK.replace("Example Corp", "Fake University of Testing")


def _without(html: str, *parts: str) -> str:
    for part in parts:
        assert part in html, part
        html = html.replace(part, "")
    return html


def _analytics_free(html: str) -> str:
    start = html.index('<section>\n <div><a href="/analytics/profile-views/')
    end = html.index("</section>", start) + len("</section>")
    return html[:start] + html[end:]


@pytest.fixture
async def dom_page():
    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch(channel="chromium", headless=True)
            page = await (await browser.new_context()).new_page()
        except Exception as exc:  # browser binary missing
            pytest.skip(f"chromium unavailable: {exc}")
        try:
            yield page
        finally:
            await browser.close()


async def _read(page: Any, body: str) -> dict[str, Any] | None:
    html = f'<!DOCTYPE html><html lang="en"><body>{body}</body></html>'

    async def handle(route: Any) -> None:
        if route.request.url == PROFILE_URL:
            await route.fulfill(content_type="text/html; charset=utf-8", body=html)
        else:
            await route.abort()

    await page.route("**/*", handle)
    await page.goto(PROFILE_URL)
    return profile_from_snapshot(await page.evaluate(PROFILE_FIELDS_JS))


async def test_own_profile_reads_every_field(dom_page):
    assert await _read(dom_page, FIXTURE) == {
        "name": "Jane Fake",
        "headline": "Fake headline about testing things",
        "location": "Faketown, Fake Province, Fakeland",
        "current_company": {"name": "Example Corp", "url": "/company/12345/"},
        "education": {
            "name": "Fake University of Testing",
            "url": "/school/24680/",
        },
        "followers": 9242,
        "connections": {"count": 500, "exact": False},
        "analytics": {
            "profile_views": 564,
            "post_impressions": 390,
            "search_appearances": 221,
        },
    }


async def test_another_members_profile_has_no_analytics_or_location(dom_page):
    html = _analytics_free(_without(FIXTURE, CONTACT_ROW))

    profile = await _read(dom_page, html)

    assert profile is not None
    assert "analytics" not in profile
    assert profile["location"] is None
    assert profile["name"] == "Jane Fake"


async def test_only_a_school_is_named_by_its_education_link(dom_page):
    profile = await _read(dom_page, _without(FIXTURE, COMPANY_BLOCK))

    assert profile is not None
    assert profile["current_company"] is None
    assert profile["education"] == {
        "name": "Fake University of Testing",
        "url": "/school/24680/",
    }


async def test_only_a_company_is_named_by_its_experience_link(dom_page):
    profile = await _read(dom_page, _without(FIXTURE, SCHOOL_BLOCK))

    assert profile is not None
    assert profile["education"] is None
    assert profile["current_company"] == {
        "name": "Example Corp",
        "url": "/company/12345/",
    }


async def test_a_lone_block_no_link_repeats_is_not_guessed(dom_page):
    # The Experience entry no longer repeats the block's label.
    html = _without(FIXTURE, SCHOOL_BLOCK).replace(
        "<span>Example Corp</span></div><div>", "<span>Renamed Co</span></div><div>"
    )

    profile = await _read(dom_page, html)

    assert profile is not None
    assert profile["current_company"] is None
    assert profile["education"] is None


async def test_a_dot_grouped_count_is_read_whole(dom_page):
    profile = await _read(
        dom_page, FIXTURE.replace("9,242 followers", "9.242 Follower")
    )

    assert profile is not None
    assert profile["followers"] == 9242


async def test_an_exact_connection_count(dom_page):
    profile = await _read(
        dom_page, FIXTURE.replace("500+ connections", "312 connections")
    )

    assert profile is not None
    assert profile["connections"] == {"count": 312, "exact": True}


async def test_a_page_without_a_top_card_has_no_profile(dom_page):
    assert await _read(dom_page, "<main><h2>Somebody</h2><p>Text</p></main>") is None


async def test_another_members_badge_is_not_the_headline(dom_page):
    assert await _read(dom_page, OTHER) == {
        "name": "Sam Sample",
        "headline": "Chair, Fake Foundation. Author of fake books",
        "location": "Sampleville, Fake State, Fakeland",
        # The lone block links nowhere and no link on the page repeats it.
        "current_company": None,
        "education": None,
        # Unlinked counts are not classified: that would mean reading words.
        "followers": None,
        "connections": None,
    }


async def test_without_contact_info_the_badge_is_still_skipped(dom_page):
    profile = await _read(dom_page, _without(OTHER, OTHER_CONTACT_ROW))

    assert profile is not None
    assert profile["headline"] == "Chair, Fake Foundation. Author of fake books"
    assert profile["location"] is None


async def test_a_lone_block_an_experience_line_repeats_is_the_company(dom_page):
    html = OTHER.replace("</main>", EXPERIENCE + "</main>")

    profile = await _read(dom_page, html)

    assert profile is not None
    assert profile["current_company"] == {
        "name": "Fake Foundation",
        "url": "/company/77777/",
    }
    assert profile["education"] is None


async def test_a_lone_block_an_education_link_repeats_is_education(dom_page):
    html = OTHER.replace(
        "</main>",
        EXPERIENCE.replace("/company/77777/", "/school/88888/") + "</main>",
    )

    profile = await _read(dom_page, html)

    assert profile is not None
    assert profile["current_company"] is None
    assert profile["education"] == {
        "name": "Fake Foundation",
        "url": "/school/88888/",
    }
