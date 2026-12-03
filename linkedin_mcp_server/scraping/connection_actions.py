"""Invitation actions taken on a loaded person page.

``connection.py`` answers what a profile's action area *says* about the
relationship and stays browser-free; this module is everything that reads
or touches that area: the structural signal probe, the More menu, the
Connect and incoming-request Accept clicks, the invite dialog, the
non-submitting note-quota probe and the verification after a write.

Per the AGENTS.md Scraping Rules every decision here rests on a URL pattern
(``/in/USER/edit/intro/``, ``/edit/forms/recommendation/``,
``/messaging/compose/``, ``/overlay/contact-info/``), on a design-system
token LinkedIn does not translate (the ``ConnectButtonstate:`` component key
and its ``_connect`` / ``_pending`` suffix, one icon id), on the *presence*
of an attribute (``aria-expanded`` on the menu opener, ``aria-label`` on a
button) or on whether an element is rendered. No label value is read
anywhere, so a German or an opaquely labelled page classifies exactly as an
English one; ``tests/test_action_signals_dom.py`` holds that line against a
real DOM in all four label sets.

The write gate is the reason the order of the checks below matters: the
Connect control is clicked only when ``has_connect_item`` is true, and the
only other thing that may open an invite dialog is the note-quota probe,
which never clicks a primary button.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus

import asyncio
import json
import logging
import re
import time

from patchright.async_api import TimeoutError as PlaywrightTimeoutError

from linkedin_mcp_server.common_utils import secure_mkdir, secure_write_text
from linkedin_mcp_server.debug_trace import get_trace_dir
from linkedin_mcp_server.privacy import redact_private_navigation_value
import linkedin_mcp_server.scraping.connection as connection
from linkedin_mcp_server.core.exceptions import InvalidReferenceError
from linkedin_mcp_server.exceptions import ActionLimitError
from linkedin_mcp_server.scraping.connect_target import (
    ConnectTarget,
    is_opaque_member_id,
)
from linkedin_mcp_server.scraping.connection import ActionSignals
from linkedin_mcp_server.scraping.identifiers import (
    normalize_person_identifier,
    person_profile_url,
)
from linkedin_mcp_server.scraping.invitation_withdrawal import InvitationWithdrawer
from linkedin_mcp_server.scraping.navigation import PageNavigator
from linkedin_mcp_server.scraping.session import ScrapingSession

logger = logging.getLogger(__name__)

_DIALOG_SELECTOR = 'dialog[open], [role="dialog"]'
_DIALOG_PREMIUM_LINK_SELECTOR = (
    'dialog[open] a[href*="/premium/"], [role="dialog"] a[href*="/premium/"]'
)
# The note editor: a <textarea> in older layouts, and since about 2026-11-25
# a tiptap/ProseMirror ``div[contenteditable=true][role=textbox]``. Measured
# 2026-11-26: "Add a note" is an <a> whose href is the profile itself; the app
# handles the click in place (no document load, the URL stays), the same
# <dialog> swaps to its compose screen, and the editor mounts 0.5-1.5 s later
# with no <textarea> anywhere on the page. Send stays disabled until the
# editor holds text. ``contenteditable="false"`` marks a non-editable island.
_DIALOG_NOTE_EDITOR = 'textarea, [contenteditable]:not([contenteditable="false"])'

# Reads what an editor holds: a textarea's value, or the text a contenteditable
# renders. Whitespace is compared collapsed, since an editor keeps a line break
# as a paragraph of its own.
_EDITOR_TEXT_JS = "(el) => el.tagName === 'TEXTAREA' ? el.value : el.innerText"

# Which of the page's dialogs is the modal the deeplink just opened. Open
# messaging-overlay conversation windows are role="dialog" too, survive
# navigation, and hug the bottom-right corner; a modal is centred on the
# horizontal axis (measured 2026-09-14: box left 364, width 552, viewport
# 1280). Positional "last button" across all dialogs resolved to a chat
# window's "Open send options" that day, one index away from its "Send".
# Vertical position is deliberately ignored: the same modal sat at top 32,
# nowhere near the vertical centre.
#
# A centred box is not yet the modal. Measured 2026-11-11: straight after
# the Connect click the invite <dialog> was open and centred while its whole
# text read "0 notifications"; about 2.5 s later it held the message, "Add a
# note" and "Send without a note", still followed by that same "0
# notifications" (a notifications counter rendered inside it). So a dialog
# counts only once it holds a rendered control outside any live region, the
# dialog itself included (``closest`` starts at the element), and live-region
# text is left out of what the readiness wait compares, so a counter ticking
# inside the dialog can neither fake nor hold back its readiness.
_INVITE_MODAL_FNS_JS = r"""
const LIVE = '[aria-live], [role="status"], [role="alert"], [role="log"]';
const CONTROLS = 'button, [role="button"], input, textarea';
const EMAIL_INPUT = 'input[type="email"], input[autocomplete="email"]';
const isShown = (el) => {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  return el.checkVisibility
    ? el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
    : getComputedStyle(el).visibility !== 'hidden';
};
const ownControls = (d, selector) => [...d.querySelectorAll(selector)].filter(
  (el) => isShown(el) && !el.closest(LIVE)
);
// The dialog's primary action (its Send): the last rendered button outside
// any live region.
const primaryButton = (d) => {
  const buttons = ownControls(d, 'button, [role="button"]');
  return buttons.length ? buttons[buttons.length - 1] : null;
};
// A control that only closes the dialog: one with no text of its own (the
// icon-only X) or one named for closing in a known locale. Measured
// 2026-12-03: the empty shell the modal mounts as holds only the X, so as
// "the last button" it was clicked as the Send and the invite went nowhere.
//
// Locale limit: CLOSE_NAME and SEND_NAME are per-locale tables (en, nl, fr,
// de, es, pt, it, pl). The structural signals carry the decision: an
// icon-only control is a close control in any locale, and a dialog with two
// text buttons besides it is rendered. SEND_NAME only lets the one-button
// layout ("Send without a note" beside a non-button "Add a note") count as
// rendered; in a locale missing from the table that layout never does, and
// the result is dialog_not_ready with nothing clicked.
const CLOSE_NAME = /\b(dismiss|close|cancel|sluiten|annuleren|fermer|annuler|schlie(ß|ss)en|abbrechen|cerrar|cancelar|fechar|chiudi|annulla|zamknij|anuluj)\b/i;
const SEND_NAME = /\b(send|senden|envoyer|verzenden|versturen|enviar|invia|inviare|wyślij)\b/i;
const squash = (s) => (s || '').replace(/\s+/g, ' ').trim();
const isCloseControl = (b) => {
  const text = squash(b.innerText);
  const label = squash(b.getAttribute('aria-label'));
  if (CLOSE_NAME.test(text) || CLOSE_NAME.test(label)) return true;
  // An icon-only button is a close control unless its label names a send.
  return !text && !SEND_NAME.test(label);
};
const actionButtons = (d) => ownControls(d, 'button, [role="button"]').filter(
  (b) => !isCloseControl(b)
);
const isSendButton = (b) => !!b && !isCloseControl(b)
  && (SEND_NAME.test(squash(b.innerText)) || SEND_NAME.test(squash(b.getAttribute('aria-label'))));
function ownText(d) {
  const copy = d.cloneNode(true);
  copy.querySelectorAll(LIVE).forEach((el) => el.remove());
  return (copy.textContent || '').replace(/\s+/g, ' ').trim();
}
function inviteModal() {
  const dialogs = [...document.querySelectorAll('dialog[open], [role="dialog"]')];
  let best = -1;
  let bestOff = Infinity;
  dialogs.forEach((d, i) => {
    if (!isShown(d)) return;
    if (ownControls(d, CONTROLS).length === 0) return;
    const r = d.getBoundingClientRect();
    const off = Math.abs(r.left + r.width / 2 - innerWidth / 2);
    if (off <= innerWidth * 0.1 && off < bestOff) {
      best = i;
      bestOff = off;
    }
  });
  return {index: best, dialog: best < 0 ? null : dialogs[best]};
}
"""

_MODAL_DIALOG_INDEX_JS = (
    "() => {"
    + _INVITE_MODAL_FNS_JS
    + """
  return inviteModal().index;
}
"""
)

# The control that opens the note editor, marked so the click lands on that
# one element and nothing near it. Measured 2026-11-25: the "Add a note to
# your invitation?" dialog renders "Add a note" as something other than a
# <button>, its only buttons being Dismiss and "Send without a note", so the
# old positional pick (second-to-last button) hit Dismiss.
#
# The pick is the one control reading "Add a note" (text or aria-label). It
# is never the primary (the dialog's last button, its Send), an element
# containing it or inside it, an icon-only control (Dismiss is one), or
# anything named Dismiss/Close/Cancel or starting with "Send", since a wrong
# click there sends the invite without the note. It must sit in the footer,
# the smallest ancestor of the primary holding a candidate, and the primary
# must be the dialog's last clickable. A primary that itself reads "Add a
# note" means the layout is mirrored and the other control may be the send,
# so nothing is clicked.
#
# Locale limit: the "Add a note" match is English only. A dialog in another
# locale has no match, so nothing is clicked and the caller reports the note
# control as not found. That is deliberate: the control beside Send cannot
# be told apart from a "send without a note" by structure alone.
_NOTE_CONTROL_MARK = "data-mcp-note-control"
_SENDS_WITHOUT_NOTE = re.compile(r"without a note", re.IGNORECASE)
_MARK_NOTE_CONTROL_JS = (
    "() => {"
    + _INVITE_MODAL_FNS_JS
    + r"""
  const MARK = 'data-mcp-note-control';
  const {dialog} = inviteModal();
  if (!dialog) return {found: false, reason: 'no invite dialog is open', controls: []};
  dialog.querySelectorAll('[' + MARK + ']').forEach((el) => el.removeAttribute(MARK));
  const NATIVE = 'button, a, [role="button"], [role="link"], label';
  const cursor = (el) => getComputedStyle(el).cursor;
  // A span or div counts where the pointer cursor starts, not where it is
  // merely inherited from a clickable parent.
  const pointerStarts = (el) => cursor(el) === 'pointer'
    && !(el.parentElement && cursor(el.parentElement) === 'pointer');
  const clickable = ownControls(dialog, NATIVE + ', span, div').filter(
    (el) => el.matches(NATIVE) || pointerStarts(el)
  );
  const outer = clickable.filter((el) => !clickable.some((o) => o !== el && o.contains(el)));
  const words = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const text = (el) => words(el.innerText);
  const label = (el) => words(el.getAttribute('aria-label'));
  const primary = primaryButton(dialog);
  const isPrimary = (el) => !!primary && (el === primary || el.contains(primary) || primary.contains(el));
  const FORBIDDEN = /^(dismiss|close|cancel)\b|^send/i;
  const forbidden = (el) => FORBIDDEN.test(text(el)) || FORBIDDEN.test(label(el));
  const controls = outer.map((el) => ({
    tag: el.tagName.toLowerCase(),
    role: el.getAttribute('role'),
    label: label(el) || null,
    text: text(el).slice(0, 40),
    primary: isPrimary(el),
  }));
  const refuse = (reason) => ({found: false, reason, controls});
  const ADD_NOTE = /^add a note$/i;
  if (!primary) return refuse('the dialog has no Send button');
  if (ADD_NOTE.test(text(primary)) || ADD_NOTE.test(label(primary))) {
    return refuse('the last button reads "Add a note", so the other control may send');
  }
  if (!isPrimary(outer[outer.length - 1])) {
    return refuse('the Send button is not the last control in the dialog');
  }
  const eligible = outer.filter((el) => text(el) && !isPrimary(el) && !forbidden(el));
  let footer = null;
  for (let a = primary.parentElement; a && dialog.contains(a); a = a.parentElement) {
    if (eligible.some((el) => a.contains(el))) {
      footer = a;
      break;
    }
  }
  const inFooter = footer ? eligible.filter((el) => footer.contains(el)) : [];
  const english = eligible.filter((el) => ADD_NOTE.test(text(el)) || ADD_NOTE.test(label(el)));
  if (english.length === 0) {
    return refuse('no control reads "Add a note" (matched in English only)');
  }
  if (english.length > 1) return refuse('more than one control reads "Add a note"');
  const pick = english[0];
  if (!inFooter.includes(pick)) {
    return refuse('the "Add a note" control is not beside the Send button');
  }
  pick.setAttribute(MARK, '');
  return {found: true, reason: '', controls};
}
"""
)

# Marks the primary for the Send click, chosen exactly as the note-control
# finder chooses the element it must never click. A primary that is a close
# control is never marked, so it can never be clicked as the Send.
_PRIMARY_MARK = "data-mcp-primary"
_MARK_PRIMARY_JS = (
    "() => {"
    + _INVITE_MODAL_FNS_JS
    + r"""
  const MARK = 'data-mcp-primary';
  const {dialog} = inviteModal();
  if (!dialog) return false;
  dialog.querySelectorAll('[' + MARK + ']').forEach((el) => el.removeAttribute(MARK));
  const primary = primaryButton(dialog);
  if (!primary || isCloseControl(primary)) return false;
  primary.setAttribute(MARK, '');
  return true;
}
"""
)

# What the readiness wait compares between polls: the modal's position among
# the dialogs, its control counts and its own text. The email field is found
# by its input type; ``actionable`` and ``send`` are what tell the rendered
# invite apart from the shell the modal mounts as.
_INVITE_DIALOG_SNAPSHOT_JS = (
    "() => {"
    + _INVITE_MODAL_FNS_JS
    + """
  const {index, dialog} = inviteModal();
  if (!dialog) return null;
  return {
    index,
    buttons: ownControls(dialog, 'button, [role="button"]').length,
    textareas: ownControls(dialog, 'textarea').length,
    emailInput: ownControls(dialog, EMAIL_INPUT).length > 0,
    text: ownText(dialog),
    actionable: actionButtons(dialog).length,
    send: isSendButton(primaryButton(dialog)),
  };
}
"""
)

# Ground truth for "did the invite go out". The profile page is not: the
# More menu's Pending key is the state the page that sent the click holds,
# and measured 2026-09-14, an invite that LinkedIn quietly dropped read on
# the profile exactly like one it delivered. The sent list is sorted newest
# first and links every row by vanity URL, so a URL match on its first page
# is locale-independent and needs no text. It is also the fallback for a
# profile whose More menu could not be read, and only that: it holds the ten
# newest invitations, so a miss there proves nothing.
_SENT_INVITATIONS_URL = "https://www.linkedin.com/mynetwork/invitation-manager/sent/"

# Anchors on the sent-invitations page whose path is exactly /in/<username>/.
# ``new URL`` normalises relative and absolute hrefs; the trailing-slash
# compare stops ``/in/itadic`` from matching ``/in/itadic2``. Scoped to
# <main>: the global nav links the account's own profile, which would
# answer yes for a check against the account itself.
_SENT_LIST_HAS_USER_JS = r"""
(username) => {
  // pathname comes back percent-encoded; vanity names may be non-ASCII.
  const want = ("/in/" + encodeURIComponent(username) + "/").toLowerCase();
  return [...document.querySelectorAll('main a[href*="/in/"]')].some((a) => {
    try {
      const path = new URL(a.href, location.origin).pathname.toLowerCase();
      return path === want || path === want.slice(0, -1);
    } catch (e) {
      return false;
    }
  });
}
"""

_BUTTON_NAME_JS = """(b) => ({
  label: b.getAttribute("aria-label"),
  text: (b.innerText || "").trim().slice(0, 40),
})"""

# Text LinkedIn surfaces outside a dialog when it refuses to open one:
# toasts and inline banners carry a live-region role. Raw text, returned
# verbatim for the caller to read; never classified here.
# Every dialog control with whether it is actually rendered. Logged next to
# the dialog text so a failed click can be read back from the log.
_DIALOG_BUTTONS_JS = r"""
() => [...document.querySelectorAll(
    'dialog[open] button, [role="dialog"] button, [role="dialog"] [role="button"]'
  )].map((b) => {
    const r = b.closest('dialog, [role="dialog"]').getBoundingClientRect();
    return {
      label: b.getAttribute("aria-label"),
      text: (b.innerText || "").trim().slice(0, 40),
      visible: b.getBoundingClientRect().width > 0,
      dialogBox: [Math.round(r.left), Math.round(r.top), Math.round(r.width)],
    };
  })
"""

_PAGE_ALERTS_JS = r"""
() => [...document.querySelectorAll('[role="alert"], [role="status"], [role="alertdialog"]')]
  .map((e) => (e.innerText || "").trim())
  .filter(Boolean)
  .join(" | ")
"""

# Shared JS helpers, inlined into every program below so one change to the
# heuristics reaches all of them. Measured live 2026-11-11 on five profiles
# (never invited and Follow-primary, Connect-primary, pending, 1st degree,
# incoming request):
#
# - The top card is the innermost <section> around the profile's
#   /overlay/contact-info/ anchor; there is exactly one, and none in the
#   `main aside` sidebar. `main` holds no h1, and its first <section> is the
#   whole profile column (activity posts, a video player's menus), so
#   neither of the older anchors scopes anything.
# - The action row is rendered twice: the in-flow one and a copy for the
#   sticky header, hidden at the top of the page and shown once it scrolls.
#   The profile read leaves the page scrolled to the bottom, so every
#   program scrolls back to the top first; and where both copies are still
#   rendered, the one outside a fixed or sticky container wins.
# - More is a `button[aria-expanded]`. A cover video's player sits above the
#   action row in the same section and carries expanders too, so the last
#   rendered one is More. Its menu is portal-mounted outside <main> with no
#   aria-controls link, and the page already holds hidden [role=menu]
#   elements (video subtitle settings): the menu is the one that became
#   rendered after the click. It is read only once its last item is one of
#   the profile links that close every measured menu (Report / Block, About
#   this member: `a[role=menuitem]` to `/in/<vanity>/`); a menu read before
#   that could be missing the Connect or Pending item.
# - The connect state is `[componentkey^="ConnectButtonstate:"]`, suffixed
#   `_connect` or `_pending`, on the Connect / Pending anchor in the top card
#   (Connect-primary) or in the More menu (everything else). The sidebar
#   cards carry the same keys for other members, which is one more reason
#   the scope is the top card or its own menu, never the document.
_PROFILE_ACTION_FNS_JS = r"""
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
// Rendered and visible: a box, and not hidden by itself or an ancestor
// (display, visibility, content-visibility, opacity).
const isRendered = (el) => {
  const r = el.getBoundingClientRect();
  if (r.width <= 0 || r.height <= 0) return false;
  return el.checkVisibility
    ? el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})
    : getComputedStyle(el).visibility !== 'hidden';
};
function inStickyCopy(el, card) {
  for (let node = el.parentElement; node && node !== card; node = node.parentElement) {
    const position = getComputedStyle(node).position;
    if (position === 'fixed' || position === 'sticky') return true;
  }
  return false;
}
// The rendered elements, preferring those outside a sticky copy whenever
// any are; DOM order is kept.
function inFlow(elements, card) {
  const rendered = elements.filter(isRendered);
  const flowing = rendered.filter((el) => !inStickyCopy(el, card));
  return flowing.length ? flowing : rendered;
}

async function scrollToTop() {
  if (window.scrollY === 0 && document.documentElement.scrollTop === 0) return;
  window.scrollTo(0, 0);
  await sleep(400);
}

function findTopCard(main) {
  const sections = new Set();
  for (const a of main.querySelectorAll('a[href*="/overlay/contact-info/"]')) {
    if (a.closest('main aside')) continue;
    const section = a.closest('section');
    if (section) sections.add(section);
  }
  return sections.size === 1 ? [...sections][0] : null;
}

function findMoreButton(card) {
  const openers = inFlow([...card.querySelectorAll('button[aria-expanded]')], card);
  return openers.length ? openers[openers.length - 1] : null;
}

// The rendered controls carrying a connect-state key with this suffix. The
// key sits on the clickable element and on its label wrapper, so both
// resolve to the one control.
function connectStateControls(scope, suffix, card) {
  const selector =
    `[componentkey^="ConnectButtonstate:"][componentkey$="_${suffix}"]`;
  const controls = new Set();
  for (const el of inFlow([...scope.querySelectorAll(selector)], card || scope)) {
    const control = el.closest('a, button, [role="menuitem"], [role="button"]');
    controls.add(control && scope.contains(control) ? control : el);
  }
  return [...controls];
}

const PROFILE_PATH = /^\/in\/[^/]+\/?$/;
function menuHasSettled(menu) {
  const items = [...menu.querySelectorAll('[role="menuitem"]')];
  const last = items[items.length - 1];
  if (!last || last.tagName !== 'A') return false;
  if ((last.getAttribute('componentkey') || '').startsWith('ConnectButtonstate:')) {
    return false;
  }
  return PROFILE_PATH.test(last.pathname);
}

// Click More and wait for its menu to render, close with a profile link and
// stop growing. Returns {clicked, menu}; menu is null when no single new
// menu settled in time.
async function openMoreMenu(card) {
  const more = findMoreButton(card);
  if (!more) return {clicked: false, menu: null};
  if (more.getAttribute('aria-expanded') === 'true') {
    more.click();
    await sleep(300);
  }
  const before = new Set(
    [...document.querySelectorAll('[role="menu"]')].filter(isRendered)
  );
  more.click();
  let candidate = null;
  let lastCount = -1;
  let stablePolls = 0;
  for (let waited = 0; waited < 5000; waited += 100) {
    await sleep(100);
    const opened = [...document.querySelectorAll('[role="menu"]')].filter(
      (m) => isRendered(m) && !before.has(m) && !m.closest('main aside')
    );
    if (opened.length !== 1) {
      candidate = null;
      continue;
    }
    const count = opened[0].querySelectorAll('[role="menuitem"]').length;
    if (opened[0] === candidate && count === lastCount && menuHasSettled(candidate)) {
      stablePolls += 1;
      if (stablePolls >= 4) return {clicked: true, menu: candidate};
    } else {
      stablePolls = 0;
    }
    candidate = opened[0];
    lastCount = count;
  }
  return {clicked: true, menu: null};
}
"""

# Locale-independent connection-state probe. Reads the top card first and
# opens More only when the card has not already answered, so a profile with
# Connect or Pending in its top card costs no click. Returns the fields of
# ``ActionSignals`` plus ``moreClicked``, which tells the caller a menu may
# be open and needs closing.
#
# The username is CSS-escaped before interpolation into the attribute
# selector to defend against malformed inputs containing characters that
# would otherwise break the selector syntax (quotes, brackets).
ACTION_SIGNALS_JS = (
    r"""
(async (username) => {
"""
    + _PROFILE_ACTION_FNS_JS
    + r"""
  const main = document.querySelector('main');
  if (!main) return null;
  await scrollToTop();

  const safe = CSS.escape(username);
  const signals = {
    topCard: false,
    editIntro: !!main.querySelector(`a[href*="/in/${safe}/edit/intro/"]`),
    pendingItem: false,
    connectItem: false,
    menuRead: false,
    recommendationLink: false,
    ignoreItem: false,
    messageItemInMenu: false,
    composeInTopCard: false,
    moreClicked: false,
  };
  const card = findTopCard(main);
  if (!card) return signals;
  signals.topCard = true;
  signals.composeInTopCard =
    inFlow([...card.querySelectorAll('a[href*="/messaging/compose/"]')], card)
      .length > 0;
  signals.pendingItem = connectStateControls(card, 'pending').length > 0;
  signals.connectItem = connectStateControls(card, 'connect').length > 0;
  if (signals.editIntro || signals.pendingItem || signals.connectItem) {
    return signals;
  }

  const opened = await openMoreMenu(card);
  signals.moreClicked = opened.clicked;
  const menu = opened.menu;
  if (!menu) return signals;
  signals.menuRead = true;
  signals.pendingItem = connectStateControls(menu, 'pending').length > 0;
  signals.connectItem = connectStateControls(menu, 'connect').length > 0;
  signals.recommendationLink = !!menu.querySelector(
    'a[href*="/edit/forms/recommendation/"]'
  );
  signals.ignoreItem = !!menu.querySelector(
    '[role="menuitem"] svg[id="xmark-outline-medium"]'
  );
  // A direct Message (profileUrn=), as opposed to "Send profile in a
  // message" (body=), which every measured menu carries.
  signals.messageItemInMenu = !!menu.querySelector(
    'a[href*="/messaging/compose/"][href*="profileUrn="]'
  );
  return signals;
})
"""
)

# Click the one ``_connect`` control: in the top card when it is there,
# otherwise in the More menu, opened again here because the signal probe
# closed it. Copies of one control (the sticky header's) share its
# component key and resolve to the in-flow one; two different keys, or
# none, click nothing. Returns {clicked, menuOpened}; after a successful
# click the menu closes on its own and the invite dialog opens, so the
# caller must not press Escape.
CLICK_CONNECT_JS = (
    r"""
(async () => {
"""
    + _PROFILE_ACTION_FNS_JS
    + r"""
  const main = document.querySelector('main');
  if (!main) return {clicked: false, menuOpened: false};
  await scrollToTop();
  const card = findTopCard(main);
  if (!card) return {clicked: false, menuOpened: false};
  let connectControls = connectStateControls(card, 'connect');
  let menuOpened = false;
  if (connectControls.length === 0) {
    const opened = await openMoreMenu(card);
    menuOpened = opened.clicked;
    if (!opened.menu) return {clicked: false, menuOpened};
    connectControls = connectStateControls(opened.menu, 'connect');
  }
  const keys = new Set(connectControls.map((c) => c.getAttribute('componentkey')));
  if (connectControls.length === 0 || keys.size !== 1) {
    return {clicked: false, menuOpened};
  }
  connectControls[0].click();
  return {clicked: true, menuOpened};
})
"""
)

# Click Accept on an incoming-request profile. The action row is the
# smallest ancestor of More holding another rendered button; measured
# 2026-11-11 it reads Accept, Save in Sales Navigator, More, with Ignore
# moved into the More menu, so no button in the row ignores the request.
#
# The row itself has to look like an incoming row, so that the program
# clicks nothing on any other profile even if it is reached by mistake: no
# compose anchor (1st degree, pending and Premium rows carry Message), no
# Follow/Following toggle (`auto-component-` keys, Follow-primary rows) and
# no connect-state control. Accept is then the first labeled button that
# is not More and carries no icon. Save in Sales Navigator has exactly the
# same shape, so "exactly one candidate" is not available as a guard: on a
# Sales Navigator account it would refuse every Accept. Order is the
# discriminator, Accept leading, and the caller verifies afterwards.
CLICK_INCOMING_ACCEPT_JS = (
    r"""
(async () => {
"""
    + _PROFILE_ACTION_FNS_JS
    + r"""
  const main = document.querySelector('main');
  if (!main) return false;
  await scrollToTop();
  const card = findTopCard(main);
  const more = card ? findMoreButton(card) : null;
  if (!more) return false;
  let row = more.parentElement;
  while (
    row &&
    row !== card &&
    ![...row.querySelectorAll('button')].some((b) => b !== more && isRendered(b))
  ) {
    row = row.parentElement;
  }
  if (!row || row === card) return false;
  const disqualifying = [
    ...row.querySelectorAll(
      'a[href*="/messaging/compose/"], [componentkey^="auto-component-"],' +
        ' [componentkey^="ConnectButtonstate:"]'
    ),
  ];
  if (inFlow(disqualifying, card).length) return false;
  const candidates = inFlow(
    [...row.querySelectorAll('button[aria-label]:not([aria-expanded])')],
    card
  ).filter((b) => !b.querySelector('svg'));
  if (!candidates.length) return false;
  const acceptButton = candidates[0];
  acceptButton.click();
  return true;
})
"""
)


def _connection_result(
    url: str,
    status: str,
    message: str,
    *,
    note_sent: bool = False,
    profile: str = "",
) -> dict[str, Any]:
    """Build a structured response for a profile connection attempt."""
    result: dict[str, Any] = {
        "url": url,
        "status": status,
        "message": message,
        "note_sent": note_sent,
    }
    if profile:
        result["profile"] = profile
    return result


def _identity_unconfirmed(url: str, why: str) -> dict[str, Any]:
    """The refusal for a member named by id whose page did not prove it."""
    return _connection_result(
        url,
        "identity_unconfirmed",
        "Could not confirm that this profile is the member asked for: "
        f"{why}. Nothing was clicked and no invitation was sent.",
    )


@dataclass(frozen=True, slots=True)
class _InviteDialog:
    """One read of the invite modal, compared whole between polls."""

    index: int
    buttons: int
    textareas: int
    email_input: bool
    text: str
    #: Rendered buttons outside live regions that are not close controls.
    actionable: int = 0
    #: Whether the primary (last) button is named as a send.
    send: bool = False

    @property
    def rendered(self) -> bool:
        """Whether the modal holds its content, not just the shell it mounts as.

        The shell's only control is the icon-only close button, and the text
        it shows is a notifications counter, so neither counts.
        """
        return self.has_text and (self.actionable >= 2 or self.send)

    @property
    def has_text(self) -> bool:
        """Whether the modal shows text of its own beyond a notifications count."""
        return bool(_NOTIFICATION_COUNT.sub("", self.text).strip())


_NOTIFICATION_COUNT = re.compile(r"\b\d+\s+notifications?\b", re.IGNORECASE)

#: Consecutive identical reads, 250 ms apart, before the modal is acted on.
_DIALOG_SETTLED_READS = 3


class _DialogNotReady(Exception):
    """The invite dialog never showed a Send button safe to click.

    Raised before anything in the dialog is clicked; the dialog has been
    dismissed by the time the caller sees it.
    """

    def __init__(self, reason: str, dialog_text: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.dialog_text = dialog_text


# Evidence for a modal that never rendered: what it holds, and whether its
# content could sit where a DOM read cannot see it (an iframe, a shadow root).
_DIALOG_DIAGNOSTICS_JS = r"""
([selector, index, limit]) => {
  const shadowHosts = (root) =>
    [...root.querySelectorAll('*')].filter((el) => el.shadowRoot).length;
  const dialog = index >= 0 ? document.querySelectorAll(selector)[index] : null;
  const html = dialog ? dialog.outerHTML : '';
  return {
    dialogHtml: html.slice(0, limit),
    dialogHtmlLength: html.length,
    dialogIframes: dialog ? dialog.querySelectorAll('iframe').length : 0,
    dialogShadowHosts: dialog ? shadowHosts(dialog) : 0,
    documentIframes: document.querySelectorAll('iframe').length,
    documentShadowHosts: shadowHosts(document),
    roleDialogs: document.querySelectorAll('[role="dialog"]').length,
    artdecoModals: document.querySelectorAll('.artdeco-modal').length,
  };
}
"""

_PAGE_EVENT_LIMIT = 200


class _PageEventLog:
    """Responses, failed requests and console errors seen while attached."""

    def __init__(self, page: Any):
        self._page = page
        self.requests: list[dict[str, Any]] = []
        self.console_errors: list[str] = []
        self._handlers = {
            "response": self._guarded(self._on_response),
            "requestfailed": self._guarded(self._on_request_failed),
            "console": self._guarded(self._on_console),
        }

    @staticmethod
    def _guarded(handler: Callable[[Any], None]) -> Callable[[Any], None]:
        # A handler that raises would surface inside the driver's event
        # dispatch, so a diagnostic read never lets an error out.
        def run(event: Any) -> None:
            try:
                handler(event)
            except Exception:
                logger.debug("Page event record failed", exc_info=True)

        return run

    def attach(self) -> None:
        for event, handler in self._handlers.items():
            self._page.on(event, handler)

    def detach(self) -> None:
        for event, handler in self._handlers.items():
            self._page.remove_listener(event, handler)

    def _on_response(self, response: Any) -> None:
        if len(self.requests) < _PAGE_EVENT_LIMIT:
            self.requests.append(
                {
                    "url": response.url,
                    "status": response.status,
                    "resource_type": response.request.resource_type,
                }
            )

    def _on_request_failed(self, request: Any) -> None:
        if len(self.requests) < _PAGE_EVENT_LIMIT:
            self.requests.append(
                {
                    "url": request.url,
                    "status": None,
                    "resource_type": request.resource_type,
                    "failure": request.failure,
                }
            )

    def _on_console(self, message: Any) -> None:
        if message.type == "error" and len(self.console_errors) < _PAGE_EVENT_LIMIT:
            self.console_errors.append(message.text)


# One main-profile read of one member, by username. The person workflow owns
# that read and this one only ever needs its ``main_profile`` text, so the
# borrow is a callable rather than the scraper: this module never learns what
# the facade is, and the day the read moves again only the wiring does.
ReadMainProfile = Callable[[str], Awaitable[dict[str, Any]]]


class ConnectionActions:
    """Send, accept and probe invitations for one LinkedIn member."""

    def __init__(
        self,
        session: ScrapingSession,
        navigator: PageNavigator,
        read_main_profile: ReadMainProfile,
    ):
        self._session = session
        self._navigator = navigator
        self._read_main_profile = read_main_profile
        self._page_events: _PageEventLog | None = None

    def _start_page_events(self) -> None:
        self._stop_page_events()
        try:
            events = _PageEventLog(self._session.page)
            events.attach()
            self._page_events = events
        except Exception:
            logger.info("Page event capture could not start", exc_info=True)

    def _stop_page_events(self) -> _PageEventLog | None:
        events, self._page_events = self._page_events, None
        if events is not None:
            try:
                events.detach()
            except Exception:
                logger.info("Page event capture could not stop", exc_info=True)
        return events

    async def _capture_dialog_not_ready(self, events: _PageEventLog | None) -> None:
        """Write what the page held when the invite dialog never rendered.

        Best effort and only into an existing trace run: a failure here is
        logged and never changes what the caller reports.
        """
        try:
            trace_dir = get_trace_dir()
            if trace_dir is None:
                return
            page = self._session.page
            stamp = f"{time.time_ns() // 1_000_000}"
            screens = trace_dir / "screens"
            secure_mkdir(screens)
            screenshot = screens / f"invite-dialog-not-ready-{stamp}.png"
            try:
                await page.screenshot(path=str(screenshot), full_page=True)
            except Exception:
                logger.info("Invite dialog screenshot failed", exc_info=True)
            try:
                dom = await page.evaluate(
                    _DIALOG_DIAGNOSTICS_JS,
                    [_DIALOG_SELECTOR, await self._modal_index(), 8192],
                )
            except Exception as exc:
                dom = {"error": str(exc)}
            report = trace_dir / f"invite-dialog-not-ready-{stamp}.json"
            secure_write_text(
                report,
                json.dumps(
                    redact_private_navigation_value(
                        {
                            "dom": dom,
                            "requests": events.requests if events else None,
                            "console_errors": (
                                events.console_errors if events else None
                            ),
                        }
                    ),
                    indent=2,
                ),
            )
            logger.info(
                "Invite dialog not-ready diagnostics: %s, screenshot %s",
                report,
                screenshot,
            )
        except Exception:
            logger.info("Invite dialog diagnostics capture failed", exc_info=True)

    async def _modal_index(self) -> int:
        """Index of the invite modal among the page's dialogs, -1 if none."""
        try:
            return int(await self._session.page.evaluate(_MODAL_DIALOG_INDEX_JS))
        except Exception:
            return -1

    async def _dialog_snapshot(self) -> _InviteDialog | None:
        try:
            data = await self._session.page.evaluate(_INVITE_DIALOG_SNAPSHOT_JS)
            return _InviteDialog(
                index=int(data["index"]),
                buttons=int(data["buttons"]),
                textareas=int(data["textareas"]),
                email_input=bool(data["emailInput"]),
                text=str(data["text"]),
                actionable=int(data["actionable"]),
                send=bool(data["send"]),
            )
        except Exception:
            return None

    async def _ready_dialog(self, *, timeout: int = 10000) -> _InviteDialog | None:
        """Poll until the invite modal is rendered and settled, ``None`` if not.

        Deliberately not "any dialog is visible": chat windows are dialogs
        that never close, so that question always answers yes. Rendered is
        ``_InviteDialog.rendered``: the modal mounts as a shell holding only
        its close button, and its content arrives seconds later. Settled
        means the same rendered read ``_DIALOG_SETTLED_READS`` times running.
        """
        deadline = asyncio.get_running_loop().time() + timeout / 1000
        last: _InviteDialog | None = None
        same = 0
        while True:
            snapshot = await self._dialog_snapshot()
            same = same + 1 if snapshot is not None and snapshot == last else 1
            last = snapshot
            if (
                snapshot is not None
                and snapshot.rendered
                and same >= _DIALOG_SETTLED_READS
            ):
                return snapshot
            if asyncio.get_running_loop().time() >= deadline:
                if snapshot is not None:
                    logger.info("Invite dialog never became ready: %s", snapshot)
                return None
            await asyncio.sleep(0.25)

    async def _dialog_is_closed(self, *, timeout: int = 1000) -> bool:
        """Poll until no invite modal is present, or ``timeout`` ms pass."""
        return await self._poll_modal(present=False, timeout=timeout)

    async def _poll_modal(self, *, present: bool, timeout: int) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout / 1000
        while True:
            if (await self._modal_index() >= 0) == present:
                return True
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.25)

    async def _invite_dialog(self):
        """Locator scoped to the invite modal; ``None`` when there is none.

        No fallback to "the first dialog": with the modal gone that is a
        chat window, and one index below its last button is its Send.
        """
        index = await self._modal_index()
        if index < 0:
            return None
        return self._session.page.locator(_DIALOG_SELECTOR).nth(index)

    async def _primary_button(self, dialog):
        """Locator for the dialog's primary (Send) button, ``None`` if unsure.

        The same element ``_MARK_NOTE_CONTROL_JS`` treats as the primary: the
        last rendered button outside any live region.
        """
        try:
            if not await self._session.page.evaluate(_MARK_PRIMARY_JS):
                return None
            marked = dialog.locator(f"[{_PRIMARY_MARK}]")
            return marked if await marked.count() == 1 else None
        except Exception:
            logger.debug("Primary dialog button read failed", exc_info=True)
            return None

    async def _primary_is_disabled(self, dialog) -> bool:
        """Whether the primary (Send) is disabled; a failed read answers no."""
        primary = await self._primary_button(dialog)
        if primary is None:
            return False
        try:
            return await primary.is_disabled(timeout=2000)
        except Exception:
            logger.debug("Primary dialog button state read failed", exc_info=True)
            return False

    async def _primary_sends_without_note(self, dialog) -> bool:
        """Whether the primary reads "without a note" (English only).

        A read that fails answers no: this is a cheap extra guard, and the
        note-control finder already refused every layout it could not place.
        """
        primary = await self._primary_button(dialog)
        if primary is None:
            return False
        try:
            name = " ".join(
                [
                    await primary.inner_text(timeout=2000),
                    await primary.get_attribute("aria-label", timeout=2000) or "",
                ]
            )
        except Exception:
            logger.debug("Primary dialog button name read failed", exc_info=True)
            return False
        return _SENDS_WITHOUT_NOTE.search(name) is not None

    async def _click_dialog_primary_button(self, *, timeout: int = 5000) -> bool:
        """Click the primary (Send) button in the open dialog.

        LinkedIn consistently places the primary action as the last button.
        Returns False (rather than raising) when the click is intercepted or
        times out, so callers can fall back to a keyboard submit. Raises
        ``_DialogNotReady`` without clicking when the last button is a close
        control or there is none: clicking that closes the dialog unsent.
        """
        dialog = await self._invite_dialog()
        if dialog is None:
            return False
        primary = await self._primary_button(dialog)
        if primary is None:
            raise _DialogNotReady(
                "the invite dialog showed no Send button (its last button is"
                " missing or only closes the dialog)"
            )
        try:
            logger.info(
                "Clicking invite dialog button: %s",
                await primary.evaluate(_BUTTON_NAME_JS),
            )
        except Exception:
            logger.debug("Invite dialog button name read failed", exc_info=True)
        try:
            await primary.click(timeout=timeout)
            return True
        except Exception:
            logger.debug("Primary dialog button click failed", exc_info=True)
            return False

    async def _click_note_control(self, dialog) -> tuple[bool, str]:
        """Click the invite dialog's "Add a note" control, or nothing.

        Returns ``(clicked, report)``; the report names why nothing was
        clicked, or what was, and lists every clickable element in the dialog.
        """
        try:
            found = await self._session.page.evaluate(_MARK_NOTE_CONTROL_JS)
        except Exception as exc:
            return False, f"The invite dialog could not be read: {exc}"
        reason = str(found.get("reason") or "") if isinstance(found, dict) else ""
        controls = found.get("controls") if isinstance(found, dict) else None
        listing = f"Clickable elements in the dialog: {controls}"
        if not isinstance(found, dict) or not found.get("found"):
            return False, f"{reason or 'the dialog read returned nothing'}. {listing}"
        marked = dialog.locator(f"[{_NOTE_CONTROL_MARK}]")
        try:
            count = await marked.count()
            if count != 1:
                return False, f"{count} elements carry the note-control mark. {listing}"
            await marked.click(timeout=5000)
        except Exception as exc:
            return False, f"The note control click failed: {exc}. {listing}"
        return True, listing

    async def _fill_note_editor(self, value: str, *, timeout: int = 5000) -> bool:
        """Fill the dialog's note editor, and confirm the note is in it.

        The editor is a textarea or a contenteditable (``_DIALOG_NOTE_EDITOR``).
        True only once the editor reads back the note, whitespace collapsed: a
        fill the editor swallowed, cut short or reformatted leaves it holding
        something else, and sending that would drop or alter the note.
        """
        dialog = await self._invite_dialog()
        if dialog is None:
            return False
        editors = dialog.locator(_DIALOG_NOTE_EDITOR)
        try:
            if await editors.count() == 0:
                return False
            editor = editors.first
            await editor.fill(value, timeout=timeout)
            return await self._editor_holds(editor, value)
        except Exception:
            logger.debug("Invite note fill failed", exc_info=True)
            return False

    async def _editor_holds(self, editor, value: str, *, timeout: int = 2000) -> bool:
        """Poll until ``editor`` reads back ``value``, whitespace collapsed."""
        want = " ".join(value.split())
        deadline = asyncio.get_running_loop().time() + timeout / 1000
        while True:
            held = " ".join(str(await editor.evaluate(_EDITOR_TEXT_JS)).split())
            if held == want:
                return True
            if asyncio.get_running_loop().time() >= deadline:
                logger.info(
                    "The note editor holds %d characters, not the %d of the note",
                    len(held),
                    len(want),
                )
                return False
            await asyncio.sleep(0.25)

    async def _dismiss_dialog(self) -> None:
        """Dismiss any open dialog via Escape key (structural)."""
        await self._session.page.keyboard.press("Escape")
        await self._dialog_is_closed(timeout=3000)

    async def _get_premium_upsell_message(self, *, timeout: int = 2500) -> str | None:
        """Return the raw LinkedIn Premium upsell dialog text when visible.

        LinkedIn intercepts invite-with-note flows with an upsell modal when
        the free personalized-note quota is exhausted. The detector itself is
        locale-independent: the modal links to ``/premium/...``. The returned
        message is the dialog text as rendered by LinkedIn, not a synthesized
        explanation.
        """
        locator = self._session.page.locator(_DIALOG_PREMIUM_LINK_SELECTOR).first
        try:
            await locator.wait_for(state="visible", timeout=timeout)
        except PlaywrightTimeoutError:
            return None
        except Exception:
            try:
                if not await locator.is_visible():
                    return None
            except Exception:
                return None

        try:
            message = await self._session.page.evaluate(
                """() => {
                    const link = document.querySelector(
                        'dialog[open] a[href*="/premium/"], [role="dialog"] a[href*="/premium/"]'
                    );
                    const dialog = link?.closest('dialog,[role="dialog"]');
                    return dialog?.innerText || dialog?.textContent || link?.innerText || '';
                }"""
            )
            if isinstance(message, str) and message.strip():
                return message.strip()
        except Exception:
            logger.debug("Could not read Premium upsell dialog text", exc_info=True)

        try:
            link_text = await locator.inner_text()
            if link_text.strip():
                return link_text.strip()
        except Exception:
            pass
        return "LinkedIn Premium upsell modal detected."

    async def _dialog_text(self) -> str:
        """Raw innerText of the open dialog, empty on any failure."""
        try:
            dialog = await self._invite_dialog()
            if dialog is None:
                return ""
            text = await dialog.inner_text(timeout=2000)
        except Exception:
            return ""
        return " ".join(text.split())

    async def _log_dialog_buttons(self) -> None:
        try:
            logger.info(
                "Invite dialog buttons: %s",
                await self._session.page.evaluate(_DIALOG_BUTTONS_JS),
            )
        except Exception:
            logger.debug("Invite dialog button dump failed", exc_info=True)

    async def _page_alerts(self) -> str:
        """Raw text of live-region banners/toasts on the page, empty if none."""
        try:
            return str(await self._session.page.evaluate(_PAGE_ALERTS_JS) or "")
        except Exception:
            return ""

    async def _invitation_in_sent_list(self, username: str) -> bool:
        """Whether ``username`` appears on the first page of sent invitations.

        One navigation. The first page holds the ten newest rows, so a
        just-sent invite is there unless ten more went out in between.
        """
        # Let the invite request finish before leaving the page: the modal
        # closes on click, not on the server's answer, and a navigation
        # aborts whatever is still in flight.
        await asyncio.sleep(1.5)
        await self._navigator._navigate_to_page(_SENT_INVITATIONS_URL)
        # Scoped to <main>: the global nav links /in/ too, and matched at
        # once on a page whose list had not rendered yet (measured: a
        # delivered invite read as absent one second after the click).
        try:
            await self._session.page.locator('main a[href*="/in/"]').first.wait_for(
                timeout=10000
            )
        except Exception:
            logger.debug("Sent-invitations list rendered no profile links")
        for _ in range(4):
            try:
                if await self._session.page.evaluate(_SENT_LIST_HAS_USER_JS, username):
                    return True
            except Exception:
                logger.debug("Sent-invitations list check failed", exc_info=True)
                return False
            await asyncio.sleep(1.5)
        return False

    async def _close_more_menu(self) -> None:
        """Close an open More menu so it cannot intercept the next action."""
        try:
            await self._session.page.keyboard.press("Escape")
        except Exception:
            logger.debug("Escape after the More-menu read failed", exc_info=True)

    async def _click_connect(self) -> bool:
        """Click the profile's Connect control, locale-independently.

        Delegates to ``CLICK_CONNECT_JS``, which clicks the one rendered
        ``_connect`` connect-state control in the top card or its More menu
        and nothing when there is not exactly one. Returns True iff the
        click landed.
        """
        try:
            data = await self._session.page.evaluate(CLICK_CONNECT_JS)
        except Exception:
            logger.debug("Connect click via JS failed", exc_info=True)
            return False
        if not isinstance(data, dict):
            return False
        if data.get("clicked"):
            return True
        if data.get("menuOpened"):
            await self._close_more_menu()
        return False

    async def _click_incoming_accept(self) -> bool:
        """Click Accept on an incoming-request profile, locale-independently.

        Delegates to ``CLICK_INCOMING_ACCEPT_JS``, which clicks the first
        labeled button of the top-card action row. The caller fires it only
        once the profile classified as ``incoming_request`` and verifies the
        transition afterwards. Returns True iff the click landed.
        """
        try:
            return bool(await self._session.page.evaluate(CLICK_INCOMING_ACCEPT_JS))
        except Exception:
            logger.debug("Incoming accept click via JS failed", exc_info=True)
            return False

    async def _read_action_signals(self, username: str) -> ActionSignals:
        """Read locale-independent structural signals for a profile's
        relationship state.

        Runs ``ACTION_SIGNALS_JS``, which reads the top card and, unless the
        card already answered, opens the More menu and reads that too. The
        menu is closed again before returning, so the page is left as it
        was found. A page without ``<main>``, or a probe that fails midway,
        yields no signals at all, which classifies as ``unavailable``; a
        failed probe may have clicked More, so it is followed by Escape too.
        """
        data: Any = None
        failed = False
        try:
            data = await self._session.page.evaluate(ACTION_SIGNALS_JS, username)
        except Exception:
            failed = True
            logger.warning(
                "Connection-state probe failed for %s", username, exc_info=True
            )
        finally:
            if failed or (isinstance(data, dict) and data.get("moreClicked")):
                await self._close_more_menu()
        if not isinstance(data, dict):
            data = {}
        return ActionSignals(
            has_top_card=bool(data.get("topCard")),
            has_edit_intro_anchor=bool(data.get("editIntro")),
            has_pending_item=bool(data.get("pendingItem")),
            has_connect_item=bool(data.get("connectItem")),
            menu_read=bool(data.get("menuRead")),
            has_recommendation_link=bool(data.get("recommendationLink")),
            has_ignore_item=bool(data.get("ignoreItem")),
            has_message_item_in_menu=bool(data.get("messageItemInMenu")),
            has_compose_anchor_in_top_card=bool(data.get("composeInTopCard")),
        )

    async def _submit_invite_dialog(
        self, note: str | None
    ) -> tuple[bool, bool, str | None, str | None, str | None]:
        """Submit the invite dialog opened by the Connect click.

        Returns ``(submitted, note_sent, note_limit_message, dialog_text,
        note_control_missing)``.

        ``dialog_text`` is the raw text of whatever dialog the click
        opened, read before anything is clicked, and ``None`` when no
        dialog opened at all. It is the only record of what LinkedIn
        actually showed: a weekly-limit or add-an-email dialog closes on
        its last button just like the invite dialog does, so ``submitted``
        alone cannot tell them apart.

        ``note_sent`` reports *delivery*, not textarea fill — it stays
        False on any failure path, including the Premium upsell that
        LinkedIn shows when the free personalized-note quota is exhausted.
        ``note_limit_message`` is the raw LinkedIn Premium dialog text when
        the upsell was detected; in that case ``submitted`` is False, the
        dialog is dismissed, and callers should surface that text directly.

        ``note_control_missing`` is set only when a note was asked for and
        the "Add a note" control could not be identified (or clicked): then
        nothing was clicked, the dialog is dismissed, and it holds the reason
        and every clickable element in the dialog.

        A dialog that shows text of its own but never a Send button (a
        weekly-limit or other notice with one "Got it") is dismissed and
        returned as not submittable, like any other dialog that is not an
        invite.

        Raises ``_DialogNotReady``, carrying ``dialog_text``, when the dialog
        never showed more than its empty shell (no text beyond a
        notifications count), or when its last button is a close control:
        then nothing in it was clicked.

        Owns dialog cleanup: the dialog is
        dismissed on every failure path, callers must not dismiss again.
        """
        ready = await self._ready_dialog()
        page_events = self._stop_page_events()
        if ready is None:
            if await self._modal_index() < 0:
                return False, False, None, None, None
            # Present but never rendered or still changing: nothing in it is
            # safe to click. A dialog with text of its own is a notice (a
            # weekly limit, say), which must not read as a dialog to retry;
            # only the empty shell is "not ready".
            await self._capture_dialog_not_ready(page_events)
            snapshot = await self._dialog_snapshot()
            dialog_text = await self._dialog_text()
            await self._log_dialog_buttons()
            await self._dismiss_dialog()
            if snapshot is not None and snapshot.has_text:
                logger.info("Invite dialog shows no Send button: %s", snapshot)
                return False, False, None, dialog_text, None
            raise _DialogNotReady(
                "the invite dialog never finished rendering a Send button",
                dialog_text,
            )
        dialog = await self._invite_dialog()
        if dialog is None:
            return False, False, None, None, None
        dialog_text = await self._dialog_text()
        logger.info("Invite dialog text: %s", dialog_text)
        await self._log_dialog_buttons()

        if ready.email_input:
            # LinkedIn asks for the member's email address before it will
            # send; the server has none to give, so the dialog is reported
            # as one that could not be submitted.
            logger.info("Invite dialog asks for the member's email")
            await self._dismiss_dialog()
            return False, False, None, dialog_text, None

        note_filled = False
        if note:
            editor_count = await dialog.locator(_DIALOG_NOTE_EDITOR).count()
            if editor_count == 0:
                clicked, report = await self._click_note_control(dialog)
                if not clicked:
                    logger.info("Invite note control not found: %s", report)
                    await self._dismiss_dialog()
                    return False, False, None, dialog_text, report
                editor_appeared = True
                try:
                    await dialog.locator(_DIALOG_NOTE_EDITOR).first.wait_for(
                        state="visible", timeout=3000
                    )
                except PlaywrightTimeoutError:
                    logger.info(
                        "Note editor did not appear after the note control click. %s",
                        report,
                    )
                    editor_appeared = False
                # LinkedIn now renders a persistent Premium nudge
                # banner on this step even when quota is NOT exhausted
                # (observed: "3 personalized invitations remaining this
                # month" alongside a live, fillable textarea). Bailing on
                # banner presence alone false-positives on every note
                # send. Only treat it as a real block when the textarea
                # never mounted at all — the one case where LinkedIn
                # actually replaces the note UI with the upsell instead of
                # showing both.
                if not editor_appeared:
                    note_limit_message = await self._get_premium_upsell_message()
                    if note_limit_message is not None:
                        logger.info("Premium upsell blocked opening invite note editor")
                        await self._dismiss_dialog()
                        return False, False, note_limit_message, dialog_text, None

            note_filled = await self._fill_note_editor(note)
            if not note_filled:
                # Same gate as the reveal step: the Premium nudge banner sits
                # beside a live textarea, so a failed fill is a quota block
                # only once no visible textarea is left. A count that fails
                # proves no absence, so it claims no block either: a false
                # block invites the caller to resend without the note.
                try:
                    editor_visible = (
                        await dialog.locator(
                            f"{_DIALOG_NOTE_EDITOR} >> visible=true"
                        ).count()
                        > 0
                    )
                except Exception:
                    editor_visible = True
                if editor_visible:
                    logger.info(
                        "Invite note fill failed without evidence of a quota block"
                    )
                    await self._dismiss_dialog()
                    return False, False, None, dialog_text, None
                note_limit_message = await self._get_premium_upsell_message()
                if note_limit_message is not None:
                    logger.info("Premium upsell blocked filling invite note")
                    await self._dismiss_dialog()
                    return False, False, note_limit_message, dialog_text, None
                await self._dismiss_dialog()
                return False, False, None, dialog_text, None

        if note and await self._primary_sends_without_note(dialog):
            # The note editor mounted beside a gating footer that still ends
            # in "Send without a note": that click would drop the note.
            logger.info("Invite dialog's Send still reads 'without a note'")
            await self._dismiss_dialog()
            return False, False, None, dialog_text, None

        if note and await self._primary_is_disabled(dialog):
            # The editor reads the note back, but LinkedIn's Send is enabled
            # by its own editor state, which the fill did not reach. A click
            # would wait out its timeout and the Enter fallback would do
            # nothing, so stop here.
            logger.info("The note is in the editor but Send stayed disabled")
            await self._dismiss_dialog()
            return False, False, None, dialog_text, None

        try:
            sent = await self._click_dialog_primary_button()
        except _DialogNotReady as exc:
            logger.info("Invite dialog not submitted: %s", exc.reason)
            await self._dismiss_dialog()
            raise _DialogNotReady(exc.reason, dialog_text) from None
        if not sent:
            # Fallback: focus the primary button so a subsequent Enter
            # targets it instead of a focused textarea (where Enter would
            # just insert a newline).
            primary = await self._primary_button(dialog)
            if primary is not None:
                try:
                    await primary.focus()
                    await self._session.page.keyboard.press("Enter")
                    sent = await self._dialog_is_closed(timeout=2000)
                except Exception:
                    logger.debug("Keyboard submit fallback failed", exc_info=True)
            if not sent:
                # The Send click can also fail because LinkedIn swapped the
                # invite dialog for the Premium upsell at submit time — the
                # original primary button is then detached or pointer-event
                # covered, so the click raises or times out. Check for the
                # upsell here so we surface the raw note-limit message
                # instead of dismissing silently and returning
                # connect_unavailable.
                if note:
                    note_limit_message = await self._get_premium_upsell_message()
                    if note_limit_message is not None:
                        logger.info(
                            "Premium upsell modal intercepted invite submit click"
                        )
                        await self._dismiss_dialog()
                        return False, False, note_limit_message, dialog_text, None
                await self._dismiss_dialog()
                return False, False, None, dialog_text, None

        dialog_closed = await self._dialog_is_closed(timeout=5000)
        if not dialog_closed:
            logger.debug("Invite dialog did not close after submit")

        # LinkedIn may swap the invite dialog for a Premium upsell when the
        # free note quota is exhausted, instead of closing it after Send —
        # the textarea was filled but the invite was not delivered, so
        # surface LinkedIn's raw dialog text. Gated on the dialog still
        # being open: the same benign nudge banner that can sit alongside a
        # live, fillable textarea (see the reveal-step fix above) can also
        # still be in the DOM for a moment right after a successful Send,
        # before it unmounts with the closing dialog. Checking unconditionally
        # here would report a genuinely delivered invite as blocked. A dialog
        # that failed to close is real evidence something went wrong; one
        # that closed on schedule is not, banner or no banner.
        if note and not dialog_closed:
            note_limit_message = await self._get_premium_upsell_message()
            if note_limit_message is not None:
                logger.info("Premium upsell modal intercepted invite submit")
                await self._dismiss_dialog()
                return False, False, note_limit_message, dialog_text, None

        return True, note_filled, None, dialog_text, None

    async def _probe_invite_note_limit(self) -> str | None:
        """Open the note editor only to read a Premium note-quota message.

        This is used when the profile exposed no Connect control. Navigating
        to the custom-invite deeplink and opening the note editor is
        non-destructive, but submitting would weaken the write gate for
        follow-only/unavailable profiles. Therefore this helper never clicks
        the primary Send button: it returns the raw LinkedIn Premium dialog
        text if LinkedIn shows it while opening the note editor, then
        dismisses the dialog.
        """
        if await self._ready_dialog() is None:
            if await self._modal_index() >= 0:
                await self._dismiss_dialog()
            return None
        dialog = await self._invite_dialog()
        if dialog is None:
            return None
        note_limit_message = await self._get_premium_upsell_message(timeout=500)
        if note_limit_message is not None:
            await self._dismiss_dialog()
            return note_limit_message

        try:
            editor_count = await dialog.locator(_DIALOG_NOTE_EDITOR).count()
        except Exception:
            editor_count = 0
        if editor_count > 0:
            await self._dismiss_dialog()
            return None

        clicked, report = await self._click_note_control(dialog)
        if not clicked:
            logger.info("Invite note control not found during quota probe: %s", report)
            await self._dismiss_dialog()
            return None
        try:
            await dialog.locator(_DIALOG_NOTE_EDITOR).first.wait_for(
                state="visible", timeout=3000
            )
        except PlaywrightTimeoutError:
            logger.info("Note editor did not appear during quota probe. %s", report)

        note_limit_message = await self._get_premium_upsell_message()
        await self._dismiss_dialog()
        return note_limit_message

    async def withdraw_invitations(
        self,
        older_than_days: int,
        *,
        exclude_usernames: list[str] | None = None,
        max_withdrawals: int = 20,
        dry_run: bool = True,
        deadline: float | None = None,
    ) -> dict[str, Any]:
        """Withdraw (or list, on a dry run) old pending sent invitations."""
        return await InvitationWithdrawer(
            self,
            sent_list_url=_SENT_INVITATIONS_URL,
        ).withdraw_invitations(
            older_than_days,
            exclude_usernames=exclude_usernames,
            max_withdrawals=max_withdrawals,
            dry_run=dry_run,
            deadline=deadline,
        )

    async def _resolve_target(self, target: ConnectTarget) -> str | dict[str, Any]:
        """The public identifier ``target`` names, or the refusal to return.

        One read of ``/in/<id>/``, which LinkedIn redirects to the member's
        public address. The identifier is taken from where the page landed and
        only when the page's own profile URN is the member asked for; nothing
        on this path clicks anything.
        """
        url = person_profile_url(target.profile_id, "/")
        profile = await self._read_main_profile(target.profile_id)
        if not profile.get("sections", {}).get("main_profile", ""):
            refusal = profile.get("section_errors", {}).get("main_profile")
            if (
                isinstance(refusal, dict)
                and refusal.get("error_type") == "limit_exceeded"
            ):
                raise ActionLimitError.from_section_error(refusal)
            return _connection_result(
                url, "unavailable", "Could not read profile page."
            )
        if not target.confirms(profile.get("profile_urn")):
            return _identity_unconfirmed(
                url, "the page that loaded did not carry that member's profile URN"
            )
        public = profile.get("public_profile_url")
        try:
            username = normalize_person_identifier(public) if public else None
        except InvalidReferenceError:
            username = None
        if username is None or is_opaque_member_id(username):
            return _identity_unconfirmed(
                url, "the page did not land on the member's public profile address"
            )
        logger.info("Resolved %s to /in/%s/", target.profile_id, username)
        return username

    async def connect_with_person(
        self,
        username: str | ConnectTarget,
        *,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Send a LinkedIn connection request or accept an incoming one.

        Detection is locale-independent (see ``connection.py``): the state
        comes from the top card and its More menu, and every state is
        reported only on positive evidence. The write gate is
        ``connectable``, which only a ``_connect`` connect-state control
        produces; the send path clicks that same control, so a Pending,
        1st-degree, follow-only or unreadable profile cannot trigger a
        write. If a note was requested and no Connect control exists, the
        custom-invite deeplink may still be opened, only as a non-submitting
        note-quota probe.
        """
        target = username if isinstance(username, ConnectTarget) else None
        if isinstance(username, ConnectTarget):
            resolved = await self._resolve_target(username)
            if isinstance(resolved, dict):
                return resolved
            username = resolved
        username = normalize_person_identifier(username)
        url = person_profile_url(username, "/")

        profile = await self._read_main_profile(username)
        page_text = profile.get("sections", {}).get("main_profile", "")
        if not page_text:
            refusal = profile.get("section_errors", {}).get("main_profile")
            if (
                isinstance(refusal, dict)
                and refusal.get("error_type") == "limit_exceeded"
            ):
                raise ActionLimitError.from_section_error(refusal)
            return _connection_result(
                url, "unavailable", "Could not read profile page."
            )
        # Again on the page every click below lands on: the address resolved
        # a moment ago is not proof of who this page is.
        if target is not None and not target.confirms(profile.get("profile_urn")):
            return _identity_unconfirmed(
                url,
                "the profile page to invite from did not carry that member's "
                "profile URN",
            )

        signals = await self._read_action_signals(username)
        state = connection.detect_connection_state(signals)
        logger.info(
            "Connection signals for %s: state=%s signals=%s", username, state, signals
        )

        # Fallback only for the states that rest on absence: a menu that could
        # not be read, signals no state explains, or a menu without a Connect
        # or Pending item, which is also what a menu read in the middle of a
        # re-render looks like. The sent list shows the newest ten
        # invitations, so a hit proves pending while a miss proves nothing,
        # and it costs a navigation a conclusive menu does not.
        if state in (
            "unavailable",
            "follow_only",
        ) and await self._invitation_in_sent_list(username):
            state = "pending"

        if state == "self_profile":
            return _connection_result(
                url,
                "connect_unavailable",
                "Cannot send a connection request to your own profile.",
                profile=page_text,
            )
        if state == "already_connected":
            return _connection_result(
                url,
                "already_connected",
                "You are already connected with this profile.",
                profile=page_text,
            )
        if state == "pending":
            return _connection_result(
                url,
                "pending",
                "A connection request is already pending for this profile.",
                profile=page_text,
            )

        if state == "incoming_request":
            # There is deliberately no locale-text fallback: accepting is
            # irreversible, so when the structural click does not land we
            # report send_failed rather than guess.
            clicked = await self._click_incoming_accept()
            if not clicked:
                return _connection_result(
                    url,
                    "send_failed",
                    "Could not find or click the Accept button.",
                    profile=page_text,
                )
            # LinkedIn propagates the accepted state asynchronously; an
            # immediate re-read can still render the old top card and
            # would report send_failed for a successful accept (observed
            # live 2026-06-11). Verify with one settle retry.
            verified_text = ""
            verified_state = None
            for attempt in range(2):
                if attempt:
                    await asyncio.sleep(3.0)
                verified = await self._read_main_profile(username)
                verified_text = verified.get("sections", {}).get("main_profile", "")
                verified_signals = await self._read_action_signals(username)
                verified_state = connection.detect_connection_state(verified_signals)
                if verified_state == "already_connected":
                    break
            if verified_state != "already_connected":
                return _connection_result(
                    url,
                    "send_failed",
                    "Accepted, but the profile did not transition to 1st-degree.",
                    profile=verified_text or page_text,
                )
            return _connection_result(
                url,
                "accepted",
                "Connection request accepted.",
                profile=verified_text,
            )

        if state != "connectable":
            # When a note is requested without a Connect control, open the
            # deeplink only as a non-submitting probe so we can report the
            # Premium note-quota block without accidentally sending from a
            # follow-only or otherwise unavailable profile.
            if note:
                logger.info(
                    "No Connect control for %s; probing custom-invite deeplink "
                    "because a personalized note was requested",
                    username,
                )
                await self._navigator._navigate_to_page(
                    "https://www.linkedin.com/preload/custom-invite/"
                    f"?vanityName={quote_plus(username)}"
                )
                note_limit_message = await self._probe_invite_note_limit()
                if note_limit_message is not None:
                    return _connection_result(
                        url,
                        "custom_note_limit_reached",
                        note_limit_message,
                        note_sent=False,
                        profile=page_text,
                    )
            if state == "unavailable":
                return _connection_result(
                    url,
                    "connect_unavailable",
                    "Could not determine this profile's connection state from"
                    " its top card and More menu; no invitation was sent.",
                    profile=page_text,
                )
            return _connection_result(
                url,
                "connect_unavailable",
                "LinkedIn did not expose a usable Connect action for this profile.",
                profile=page_text,
            )

        self._start_page_events()
        clicked = await self._click_connect()
        if not clicked:
            self._stop_page_events()
            return _connection_result(
                url,
                "connect_unavailable",
                "LinkedIn showed a Connect action for this profile, but it could"
                " not be clicked; no invitation was sent.",
                profile=page_text,
            )

        not_ready: str | None = None
        try:
            (
                submitted,
                note_sent,
                note_limit_message,
                dialog_text,
                note_control_missing,
            ) = await self._submit_invite_dialog(note)
        except _DialogNotReady as exc:
            submitted = note_sent = False
            note_limit_message = note_control_missing = None
            dialog_text = exc.dialog_text
            not_ready = exc.reason
        if note_control_missing is not None:
            return _connection_result(
                url,
                "note_control_not_found",
                "LinkedIn's invite dialog showed no control that could be told"
                " apart as the one that adds a note, so nothing in it was clicked"
                " and no invitation was sent."
                f" Dialog text: {dialog_text}. {note_control_missing}",
                profile=page_text,
            )
        if note_limit_message is not None:
            return _connection_result(
                url,
                "custom_note_limit_reached",
                note_limit_message,
                note_sent=False,
                profile=page_text,
            )
        if not submitted and dialog_text is not None and not_ready is None:
            return _connection_result(
                url,
                "connect_unavailable",
                "LinkedIn opened a dialog that could not be submitted as an invite."
                f" Dialog text: {dialog_text}",
                profile=page_text,
            )
        no_dialog = not submitted and not_ready is None
        landed = alerts = ""
        if no_dialog:
            # Read before the sent-list navigation leaves the page. Measured
            # 2026-09-14 on an account with ~255 pending invites: Connect did
            # nothing even when clicked by hand, so this is usually LinkedIn
            # refusing, and its notice is the caller's only clue.
            landed = self._session.page.url
            alerts = await self._page_alerts()

        # The click itself may have sent the invite without asking for a
        # note, so even a click that opened no dialog is checked against the
        # sent list before it is reported as unsent.
        try:
            listed = await self._invitation_in_sent_list(username)
        except Exception as exc:
            # The write may already have happened; a failed read must not
            # hide it.
            logger.warning("Could not verify invitation to %s: %s", username, exc)
            return _connection_result(
                url,
                "send_unverified",
                (
                    "Clicked Connect; no invite dialog opened"
                    if no_dialog
                    else "Clicked Connect; nothing in the invite dialog was"
                    f" clicked ({not_ready})"
                    if not_ready is not None
                    else "Submitted the invite dialog"
                )
                + " but could not read the sent invitations list to confirm"
                f" whether it was sent: {exc}",
                note_sent=note_sent,
                profile=page_text,
            )
        if listed:
            return _connection_result(
                url,
                "connected",
                "Connection request sent; it appears in the sent invitations list."
                + (
                    " LinkedIn sent it on the Connect click without an invite"
                    " dialog, so no note was attached."
                    if (no_dialog or not_ready is not None) and note
                    else ""
                ),
                note_sent=note_sent,
                profile=page_text,
            )
        if not_ready is not None:
            return _connection_result(
                url,
                "dialog_not_ready",
                f"LinkedIn's invite dialog was not ready to send: {not_ready}."
                " Nothing in the dialog was clicked, and the sent invitations"
                " list does not show an invitation."
                f" Dialog text: {dialog_text}",
                profile=page_text,
            )
        if no_dialog:
            return _connection_result(
                url,
                "dialog_not_found",
                "LinkedIn opened no invite dialog after the Connect click"
                f" (landed on {landed}; selector {_DIALOG_SELECTOR!r}), and the"
                " invitation does not appear in the sent invitations list."
                + (f" Page notice: {alerts}" if alerts else ""),
                profile=page_text,
            )
        # The sent list can lag a delivered invite. Only a real Send was
        # clicked to get here, so a profile that now reads Pending says the
        # invite may well exist, and calling it not_sent invites a resend.
        try:
            await self._read_main_profile(username)
            pending = (await self._read_action_signals(username)).has_pending_item
        except Exception:
            logger.warning(
                "Could not re-read %s after the sent-list miss", username, exc_info=True
            )
            pending = False
        if pending:
            return _connection_result(
                url,
                "send_unverified",
                "Submitted the invite dialog and the profile now shows Pending,"
                " but the sent invitations list does not list the invitation;"
                " check LinkedIn before retrying."
                f" Dialog text: {dialog_text}",
                note_sent=note_sent,
                profile=page_text,
            )
        return _connection_result(
            url,
            "not_sent",
            "Submitted the invite dialog but the invitation does not appear in"
            f" the sent invitations list. Dialog text: {dialog_text}",
            note_sent=False,
            profile=page_text,
        )
