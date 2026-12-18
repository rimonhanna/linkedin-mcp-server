"""Every tool call leaves exactly one line naming who, what and how it ended."""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.middleware import Middleware

from linkedin_mcp_server import audit_log
from linkedin_mcp_server.audit_log import MAX_ARGUMENT_CHARS, AuditLogMiddleware
from linkedin_mcp_server.exceptions import AccountCooldownError


def _server(path: Path) -> FastMCP:
    mcp = FastMCP("test", mask_error_details=True)
    mcp.add_middleware(AuditLogMiddleware(path))

    @mcp.tool
    async def echo(text: str) -> str:
        return text

    @mcp.tool
    async def broken() -> str:
        raise KeyError("boom")

    @mcp.tool
    async def paused() -> str:
        error = AccountCooldownError(
            datetime.now(timezone.utc) + timedelta(hours=1), reason="cooling"
        )
        raise ToolError(str(error)) from error

    @mcp.tool
    async def capped() -> dict:
        return {
            "status": "not_sent",
            "section_errors": {
                "leads": {"error_type": "limit_exceeded", "error_message": "cap"},
            },
        }

    return mcp


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


async def test_one_line_per_call_with_user_tool_and_outcome(tmp_path, monkeypatch):
    path = tmp_path / "audit.jsonl"
    monkeypatch.setattr(
        audit_log,
        "get_access_token",
        lambda: AccessToken(
            token="secret-bearer",
            client_id="c",
            scopes=[],
            claims={"preferred_username": "Alice@Example.com", "oid": "o1"},
        ),
    )

    async with Client(_server(path)) as client:
        await client.call_tool("echo", {"text": "hi"})
        await client.call_tool("echo", {"text": "again"})

    lines = _lines(path)
    assert [(line["tool"], line["outcome"]) for line in lines] == [
        ("echo", "ok"),
        ("echo", "ok"),
    ]
    assert lines[0]["user"] == "alice@example.com"
    assert lines[0]["oid"] == "o1"
    assert lines[0]["arguments"] == {"text": "hi"}
    assert isinstance(lines[0]["duration_ms"], int)
    assert datetime.fromisoformat(lines[0]["ts"]).utcoffset() == timedelta(0)
    assert "secret-bearer" not in path.read_text()


async def test_long_arguments_are_truncated(tmp_path):
    path = tmp_path / "audit.jsonl"

    async with Client(_server(path)) as client:
        await client.call_tool("echo", {"text": "x" * 2000})

    (line,) = _lines(path)
    assert line["user"] == "local"
    recorded = line["arguments"]["text"]
    assert recorded.startswith("x" * MAX_ARGUMENT_CHARS)
    assert len(recorded) < 2000
    assert "[2000 chars]" in recorded


async def test_a_failing_tool_still_gets_an_error_line(tmp_path):
    path = tmp_path / "audit.jsonl"

    async with Client(_server(path)) as client:
        result = await client.call_tool("broken", {}, raise_on_error=False)

    assert result.is_error
    (line,) = _lines(path)
    assert (line["tool"], line["outcome"], line["error_type"]) == (
        "broken",
        "error",
        "KeyError",
    )


async def test_a_result_that_reports_a_stop_says_so(tmp_path):
    path = tmp_path / "audit.jsonl"

    async with Client(_server(path)) as client:
        await client.call_tool("capped", {})
        await client.call_tool("echo", {"text": "hi"})

    capped, echoed = _lines(path)
    assert capped["outcome"] == "ok"
    assert capped["result_status"] == "not_sent"
    assert capped["section_errors"] == {"leads": "limit_exceeded"}
    assert "result_status" not in echoed and "section_errors" not in echoed


async def test_a_pacing_refusal_is_recorded_as_refused(tmp_path):
    path = tmp_path / "audit.jsonl"

    async with Client(_server(path)) as client:
        await client.call_tool("paused", {}, raise_on_error=False)

    (line,) = _lines(path)
    assert (line["outcome"], line["error_type"]) == ("refused", "AccountCooldownError")


async def test_an_unwritable_log_does_not_lose_the_result(tmp_path, caplog):
    path = tmp_path / "audit.jsonl"
    mcp = _server(path)
    path.unlink()
    path.mkdir()  # every append now fails

    with caplog.at_level(logging.ERROR, logger="linkedin_mcp_server.audit_log"):
        async with Client(mcp) as client:
            result = await client.call_tool("echo", {"text": "kept"})

    assert result.data == "kept"
    assert any("Could not write the audit line" in r.message for r in caplog.records)


async def test_a_call_cancelled_while_queued_is_recorded(tmp_path):
    """Outermost, so a call stopped before the serializing layer let it in counts."""
    from linkedin_mcp_server.server import create_mcp_server
    from linkedin_mcp_server.server_role import reset_process_role_for_testing
    from linkedin_mcp_server.sequential_tool_middleware import (
        SequentialToolExecutionMiddleware,
    )

    reset_process_role_for_testing()
    mcp = create_mcp_server(audit_log_path=tmp_path / "audit.jsonl")
    kinds = [type(m) for m in mcp.middleware]
    assert kinds.index(AuditLogMiddleware) < kinds.index(
        SequentialToolExecutionMiddleware
    )

    path = tmp_path / "queued.jsonl"
    gate = asyncio.Event()
    queued = FastMCP("test")
    queued.add_middleware(AuditLogMiddleware(path))

    class Hold(Middleware):
        """Stands in for the serializing layer: the call waits here."""

        async def on_call_tool(self, context, call_next):
            await gate.wait()
            return await call_next(context)

    queued.add_middleware(Hold())

    @queued.tool
    async def echo(text: str) -> str:
        return text

    async with Client(queued) as client:
        call = asyncio.create_task(client.call_tool("echo", {"text": "x"}))
        await asyncio.sleep(0.2)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        for _ in range(50):
            if path.read_text():
                break
            await asyncio.sleep(0.05)

    (line,) = _lines(path)
    assert line["outcome"] == "cancelled"
