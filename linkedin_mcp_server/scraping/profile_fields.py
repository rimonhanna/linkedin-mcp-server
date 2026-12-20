"""Structured fields read off a person page that is already loaded.

The main profile page carries the top card (name, headline, location, follower
and connection counts, current company and school) and, on the member's own
profile, an analytics block. ``PROFILE_FIELDS_JS`` reads them in one
``page.evaluate`` on the page ``main_profile`` just captured, so no navigation
is added. Measured on 2026-12-20 against ``/in/me/`` with the interface in
English: the page has no ``h1``; the top card's only heading is an ``h2``.

Every element is found by an href, an attribute or its position next to one,
never by its words. The numbers are read as the first count in a link's text,
which holds for the measured en-US page; a locale that puts a different number
before the count would be misread, and one that writes none leaves it null.
"""

from __future__ import annotations

import re
from typing import Any

from linkedin_mcp_server.scraping.search_parse import parse_count

# Returns null when the page has no top card, so the caller can omit the key.
PROFILE_FIELDS_JS = r"""() => {
    const cards = document.querySelectorAll(
        '[id^="com.linkedin.sdui.profile.card.ref"][id$="Topcard"]'
    );
    if (cards.length !== 1) return null;
    const card = cards[0];
    const norm = value => (value || '').replace(/\s+/g, ' ').trim();
    const text = node => (node ? norm(node.innerText) : '');

    const heading = card.querySelector('h2');
    const name = text(heading) || null;

    // The text column holds the name row, the headline and the location row.
    // The name row can carry a paragraph of its own (another member's degree
    // badge), so the headline is the column's first DIRECT paragraph that
    // renders text; a hidden one sits beside it, so innerText, not
    // textContent. The location row is the one holding the contact-info link.
    const firstDirect = parent => {
        for (const p of parent.querySelectorAll(':scope > p')) {
            const value = text(p);
            if (value) return value;
        }
        return null;
    };
    let headline = null;
    let location = null;
    const contact = card.querySelector('a[href*="/overlay/contact-info/"]');
    const contactP = contact && contact.closest('p');
    const row = contactP && contactP.parentElement;
    if (row) {
        const first = row.querySelector(':scope > p');
        if (first && first !== contactP) location = text(first) || null;
        if (row.parentElement) headline = firstDirect(row.parentElement);
    } else if (heading) {
        // Without that link the column is the first ancestor of the name with
        // more than the name row and one paragraph (a badge row has exactly
        // that). Past the company and school blocks it is not the column.
        let child = heading;
        while (child.parentElement && child.parentElement !== card) {
            const parent = child.parentElement;
            if (parent.querySelector('div[role][tabindex]')) break;
            if (parent.children.length > 2) {
                headline = firstDirect(parent);
                if (headline) break;
            }
            child = parent;
        }
    }

    const linkText = selector => {
        const a = card.querySelector(selector);
        return a ? text(a) || null : null;
    };

    // Current company and school: the top card's focusable blocks that pair a
    // logo with a label. The cover photo is one too, without a label.
    const blocks = [];
    for (const block of card.querySelectorAll('div[role][tabindex]')) {
        if (!block.querySelector('img[alt]')) continue;
        const label = text(block.querySelector('p span'));
        if (label) blocks.push(label);
    }

    const links = selector => {
        const seen = new Set();
        const out = [];
        for (const a of document.querySelectorAll(selector)) {
            const href = a.getAttribute('href') || '';
            if (card.contains(a) || seen.has(href)) continue;
            seen.add(href);
            const lines = (a.innerText || '').split('\n').map(norm).filter(Boolean);
            if (lines.length) out.push({ href, lines });
        }
        return out;
    };

    // Rendered twice on the page; the first of each is enough.
    const analytic = selector => {
        const a = document.querySelector(selector);
        return a ? text(a) || null : null;
    };

    return {
        name,
        headline,
        location,
        followers: linkText('a[href*="/people-follow/followers"]'),
        connections: linkText('a[href*="/mynetwork/invite-connect/connections/"]'),
        blocks: blocks.slice(0, 2),
        companyLinks: links('main a[href*="/company/"]'),
        schoolLinks: links('main a[href*="/school/"]'),
        analytics: {
            profile_views: analytic('a[href*="/analytics/profile-views/"]'),
            post_impressions: analytic(
                'a[href*="/analytics/creator/content/"][href*="metricType=IMPRESSIONS"]'
            ),
            search_appearances: analytic('a[href*="/analytics/search-appearances/"]'),
        },
    };
}"""

# A count as LinkedIn groups it (",", ".", thin or no-break space), with an
# optional K/M magnitude that is not the start of a word, and an optional "+".
_FIRST_COUNT = re.compile(
    r"(?P<num>\d+(?:[.,\u202f\u00a0 ]\d{3})*(?:[.,]\d{1,2})?)"
    r"(?:\s?(?P<suffix>[KkMm])(?!\w))?"
    r"(?P<plus>\+)?"
)


def first_count(value: Any) -> tuple[int, bool] | None:
    """The first count in ``value`` and whether it is exact (no trailing "+")."""
    if not isinstance(value, str):
        return None
    m = _FIRST_COUNT.search(value)
    if not m:
        return None
    count = parse_count(m.group("num") + (m.group("suffix") or ""))
    if count is None:
        return None
    return count, m.group("plus") is None


def _str(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _path(href: str) -> str | None:
    """A LinkedIn link as a relative path without its query."""
    path = re.sub(r"^https?://[^/]+", "", href).split("?", 1)[0].split("#", 1)[0]
    return path if path.startswith("/") else None


def _match(label: str, links: Any) -> str | None:
    """The path of the first link one of whose lines, or ``·`` parts, is ``label``."""
    if not isinstance(links, list):
        return None
    for link in links:
        if not isinstance(link, dict) or not isinstance(link.get("href"), str):
            continue
        lines = link.get("lines")
        if not isinstance(lines, list):
            continue
        # An Experience line can join the company to more with " · "
        # ("Example Corp · Full-time"); the separator carries no words.
        segments = {
            part.strip()
            for line in lines
            if isinstance(line, str)
            for part in line.split("·")
        }
        if label in segments:
            return _path(link["href"])
    return None


def _affiliations(
    raw: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Current company and education from the top card's labelled blocks.

    The top card shows the company first and the school second, but either
    can be missing, so a block is named by the Experience or Education link
    whose text it repeats. Order is trusted only when both blocks are there.
    """
    blocks = [b for b in raw.get("blocks") or [] if isinstance(b, str) and b]
    company_links, school_links = raw.get("companyLinks"), raw.get("schoolLinks")
    matched = [
        (label, _match(label, company_links), _match(label, school_links))
        for label in blocks[:2]
    ]
    company: dict[str, Any] | None = None
    school: dict[str, Any] | None = None
    if len(matched) == 2:
        (first, first_co, first_sc), (second, second_co, second_sc) = matched
        if (first_sc and not first_co) or (second_co and not second_sc):
            first, first_co, first_sc, second, second_co, second_sc = (
                second,
                second_co,
                second_sc,
                first,
                first_co,
                first_sc,
            )
        company = {"name": first, "url": first_co}
        school = {"name": second, "url": second_sc}
    elif len(matched) == 1:
        label, co, sc = matched[0]
        if co:
            company = {"name": label, "url": co}
        elif sc:
            school = {"name": label, "url": sc}
    return company, school


def profile_from_snapshot(raw: Any) -> dict[str, Any] | None:
    """Turn ``PROFILE_FIELDS_JS``'s answer into the result's ``profile`` value."""
    if not isinstance(raw, dict):
        return None
    followers = first_count(raw.get("followers"))
    connections = first_count(raw.get("connections"))
    company, school = _affiliations(raw)
    profile: dict[str, Any] = {
        "name": _str(raw.get("name")),
        "headline": _str(raw.get("headline")),
        "location": _str(raw.get("location")),
        "current_company": company,
        "education": school,
        "followers": followers[0] if followers else None,
        "connections": (
            {"count": connections[0], "exact": connections[1]} if connections else None
        ),
    }
    analytics_raw = raw.get("analytics")
    if isinstance(analytics_raw, dict):
        analytics = {}
        for key in ("profile_views", "post_impressions", "search_appearances"):
            count = first_count(analytics_raw.get(key))
            if count:
                analytics[key] = count[0]
        if analytics:
            profile["analytics"] = analytics
    return profile
