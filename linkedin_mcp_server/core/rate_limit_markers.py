"""What a throttled navigation looks like from the driver's side.

Kept in ``core`` because both the auth probe (``core/auth.py``,
``drivers/browser.py``) and the scraping navigator read them, and the probe
must not import the scraping package to do so. ``scraping/rate_limit.py``
re-exports them next to the backoff parameters.
"""

import re
from typing import Any

# A 429 that Chromium *does* commit comes back as an ordinary response, and
# the reason ``page.goto``'s return value is never discarded. Measured against
# a local server answering 429, with and without a body, under both
# ``wait_until="domcontentloaded"`` and ``"commit"``: ``goto`` returns rather
# than raising, ``status`` is 429 and ``Retry-After`` survives on ``headers``.
HTTP_TOO_MANY_REQUESTS = 429

# Throttling's other shape: LinkedIn bounces a request it will not serve
# between routes until Chromium gives up. The loop can pass through an auth
# route, so the URL it stops on says nothing about the session, and no barrier
# is read off a page that ended this way.
REDIRECT_LOOP_NAV_FAILURE = "ERR_TOO_MANY_REDIRECTS"

# A hard 429 never reaches `detect_rate_limit`, which reads a page that
# loaded. Measured live: LinkedIn answers a throttled navigation with a 429
# that Chromium refuses to commit, so `page.goto` raises
# `net::ERR_HTTP_RESPONSE_CODE_FAILURE` and the tab shows Chromium's own
# "This page isn't working / HTTP ERROR 429" interstitial instead of a
# document. The net error token is the classifier because it is a Chromium
# constant; the interstitial's prose is browser chrome and is translated, so
# matching it would break the locale-independence rule.
#
# The token alone is NOT a 429. Chromium raises it for any response code the
# navigation stack refuses, 404 and 403 and 5xx included, so treating it as a
# rate limit on its own told a user who mistyped a username to wait five
# minutes and skipped the not-found branch in `error_handler` entirely. It is
# therefore only half the signal: the status has to be corroborated off the
# interstitial before this is called a rate limit, and an uncorroborated
# refusal is re-raised as the navigation error it already was.
HTTP_STATUS_NAV_FAILURE = "ERR_HTTP_RESPONSE_CODE_FAILURE"

# The status on Chromium's own error page, as digits. The words around it are
# translated; the number is not, which is the whole reason to match on it
# rather than on "too many requests". Bounded by a word boundary so a 429 in a
# URL or a timestamp elsewhere on the page cannot stand in for the status.
HTTP_STATUS_ON_INTERSTITIAL = re.compile(r"\b429\b")


async def refusal_shows_429(page: Any) -> bool:
    """Whether the error page a refused navigation left in *page* says 429.

    Fails closed: a body that cannot be read is not evidence of a rate limit.
    """
    try:
        body = await page.evaluate("() => document.body?.innerText || ''")
    except Exception:
        return False
    return bool(HTTP_STATUS_ON_INTERSTITIAL.search(str(body)))
