"""One JSON line per tool call: who called what, with what, and how it ended.

Read it with ``jq``, for example every call one person made::

    jq -c 'select(.user == "alice@example.com")' ~/.linkedin-mcp/audit.jsonl

A line that cannot be written is logged as an error and the call's own result
still goes back to the caller. Failing the call instead would not undo it: by
the time the line is written the tool has already run, possibly a write on
LinkedIn, and an error would invite the client to send it again. The file is
opened once at startup, so a path that cannot be written stops the server
there rather than on the first call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mcp.types as mt
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import CallNext, Middleware, MiddlewareContext
from fastmcp.tools import ToolResult

from linkedin_mcp_server.common_utils import secure_mkdir
from linkedin_mcp_server.exceptions import (
    AccountCooldownError,
    ActionLimitError,
    BrowserBusyError,
)

logger = logging.getLogger(__name__)

#: The ``client_id`` the daemon owner's static-token verifier gives every
#: request, all of which come from this installation's own frontends.
STATIC_TOKEN_CLIENT_ID = "linkedin-mcp-frontend"
STATIC_TOKEN_USER = "daemon-frontend"
#: No authentication at all: stdio, or HTTP without a sign-in provider.
UNAUTHENTICATED_USER = "local"

MAX_ARGUMENT_CHARS = 500

# Refusals by the server's own pacing and profile guards, before or instead of
# LinkedIn being asked anything.
_REFUSALS: tuple[type[BaseException], ...] = (
    AccountCooldownError,
    ActionLimitError,
    BrowserBusyError,
)


def _truncated(value: Any) -> Any:
    if isinstance(value, str):
        if len(value) <= MAX_ARGUMENT_CHARS:
            return value
        return value[:MAX_ARGUMENT_CHARS] + f"...[{len(value)} chars]"
    if isinstance(value, dict):
        return {str(key): _truncated(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_truncated(item) for item in value]
    return value


def _caller() -> dict[str, Any]:
    """User, subject and oid of the request's token. Never the token itself."""
    # Here rather than at the top: the provider module pulls in authlib and
    # the Azure provider, which a server without sign-in never needs.
    from linkedin_mcp_server.oauth import user_email

    access = get_access_token()
    if access is None:
        return {"user": UNAUTHENTICATED_USER}
    claims = access.claims or {}
    if email := user_email(claims):
        user = email
    elif access.client_id == STATIC_TOKEN_CLIENT_ID:
        user = STATIC_TOKEN_USER
    else:
        user = f"client:{access.client_id}"
    caller: dict[str, Any] = {"user": user}
    for claim in ("sub", "oid"):
        if isinstance(claims.get(claim), str):
            caller[claim] = claims[claim]
    return caller


def _result_summary(result: ToolResult) -> dict[str, Any]:
    """What the tool's own answer says happened, beyond having returned.

    A tool that hit a pacing cap, sent nothing, or could not confirm a write
    still returns normally, with that in ``status`` and ``section_errors``.
    Without them a capped call and a sent one would read the same here.
    """
    content = result.structured_content
    if not isinstance(content, dict):
        return {}
    summary: dict[str, Any] = {}
    if isinstance(status := content.get("status"), str):
        summary["result_status"] = status
    section_errors = content.get("section_errors")
    if isinstance(section_errors, dict):
        summary["section_errors"] = {
            str(name): error.get("error_type") if isinstance(error, dict) else None
            for name, error in section_errors.items()
        }
    return summary


def _outcome(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, asyncio.CancelledError):
        # Not "error": the caller gave up, and a write may already have left
        # the browser before it did.
        return {"outcome": "cancelled"}
    chain: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__
    refusal = next((e for e in chain if isinstance(e, _REFUSALS)), None)
    if refusal is not None:
        return {"outcome": "refused", "error_type": type(refusal).__name__}
    # The innermost cause names the failure; the outer ToolError only says that
    # the masking wrapped something.
    return {"outcome": "error", "error_type": type(chain[-1]).__name__}


class AuditLogMiddleware(Middleware):
    """Append one line per tool call to *path*, however the call ends.

    Install it outermost: a call spends most of its life queued behind the
    serializing middleware, and one cancelled while waiting there has to be
    recorded too.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        secure_mkdir(path.parent)
        # Opened here once to fail at startup, and owner-only: the lines carry
        # email addresses and message text.
        os.close(os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600))

    def _append(self, line: str) -> None:
        # One write of a whole line on an O_APPEND descriptor, under a lock,
        # so concurrent calls never interleave inside a line.
        with self._lock:
            fd = os.open(self._path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)

    def _record(self, entry: dict[str, Any]) -> None:
        try:
            self._append(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except Exception:
            logger.exception(
                "Could not write the audit line for tool %r to %s",
                entry.get("tool"),
                self._path,
            )

    async def on_call_tool(
        self,
        context: MiddlewareContext[mt.CallToolRequestParams],
        call_next: CallNext[mt.CallToolRequestParams, ToolResult],
    ) -> ToolResult:
        entry: dict[str, Any] = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
        }
        try:
            entry.update(_caller())
        except Exception:
            logger.exception("Could not identify the caller for the audit log")
            entry["user"] = None
        entry["tool"] = context.message.name
        entry["arguments"] = _truncated(context.message.arguments or {})
        started = time.monotonic()
        try:
            result = await call_next(context)
        except (Exception, asyncio.CancelledError) as exc:
            entry.update(_outcome(exc))
            entry["duration_ms"] = round((time.monotonic() - started) * 1000)
            self._record(entry)
            raise
        entry["outcome"] = "ok"
        try:
            entry.update(_result_summary(result))
        except Exception:
            logger.exception("Could not summarise the result for the audit log")
        entry["duration_ms"] = round((time.monotonic() - started) * 1000)
        self._record(entry)
        return result
