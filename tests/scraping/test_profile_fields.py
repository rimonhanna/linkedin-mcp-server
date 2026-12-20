"""The parsing half of the profile read: ``profile_from_snapshot``."""

from __future__ import annotations

import pytest

from linkedin_mcp_server.scraping.profile_fields import (
    first_count,
    profile_from_snapshot,
)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("9,242 followers", (9242, True)),
        ("9.242 Follower", (9242, True)),
        ("9\u202f242 abonnés", (9242, True)),
        ("500+ connections", (500, False)),
        ("1.2K followers", (1200, True)),
        ("500 Mitglieder", (500, True)),
        ("390 post impressions Past 7 days", (390, True)),
        ("no number", None),
        (None, None),
    ],
)
def test_first_count(text, expected):
    assert first_count(text) == expected


def _snapshot(blocks, companies=(), schools=()):
    return {
        "blocks": list(blocks),
        "companyLinks": [{"href": h, "lines": [n]} for n, h in companies],
        "schoolLinks": [{"href": h, "lines": [n]} for n, h in schools],
    }


def test_a_school_shown_first_is_still_education():
    profile = profile_from_snapshot(
        _snapshot(
            ["Fake School", "Fake Co"],
            companies=[("Fake Co", "https://www.linkedin.com/company/1/?x=y")],
            schools=[("Fake School", "/school/2/")],
        )
    )

    assert profile is not None
    assert profile["current_company"] == {"name": "Fake Co", "url": "/company/1/"}
    assert profile["education"] == {"name": "Fake School", "url": "/school/2/"}


def test_two_unmatched_blocks_are_named_by_order_without_links():
    profile = profile_from_snapshot(_snapshot(["First", "Second"]))

    assert profile is not None
    assert profile["current_company"] == {"name": "First", "url": None}
    assert profile["education"] == {"name": "Second", "url": None}


def test_unknown_fields_are_null_and_analytics_absent():
    assert profile_from_snapshot({}) == {
        "name": None,
        "headline": None,
        "location": None,
        "current_company": None,
        "education": None,
        "followers": None,
        "connections": None,
    }


def test_not_a_snapshot_is_no_profile():
    assert profile_from_snapshot(None) is None
