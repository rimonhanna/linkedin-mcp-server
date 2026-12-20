"""The server `main()` builds from a sign-in configuration is actually guarded.

Driven through `cli_main.main` with only the transport stubbed, so dropping
any link between the loaded settings and the served app fails here.
"""

from pathlib import Path

import httpx
import pytest
from fastmcp import FastMCP

import linkedin_mcp_server.cli_main as cli_main
from linkedin_mcp_server import server as server_module
from linkedin_mcp_server.audit_log import AuditLogMiddleware
from linkedin_mcp_server.config.loaders import load_config
from linkedin_mcp_server.oauth import AllowlistedAzureProvider

_BASE = "https://mcp.example.com"


def _serve(monkeypatch, tmp_path: Path) -> tuple[FastMCP, dict]:
    """Run main() once; return the server it built and what it ran it with."""
    from linkedin_mcp_server.server_role import reset_process_role_for_testing

    for key, value in {
        "OAUTH_PROVIDER": "azure",
        "AZURE_CLIENT_ID": "client",
        "AZURE_CLIENT_SECRET": "secret",
        "AZURE_TENANT_ID": "11111111-2222-3333-4444-555555555555",
        "OAUTH_BASE_URL": _BASE,
        "OAUTH_ALLOWED_EMAILS": "alice@example.com",
        "USER_DATA_DIR": str(tmp_path / ".linkedin-mcp" / "profile"),
    }.items():
        monkeypatch.setenv(key, value)
    config = load_config(["--transport", "streamable-http"])
    config.is_interactive = False

    monkeypatch.setattr(cli_main, "load_config", lambda _argv: config)
    monkeypatch.setattr(cli_main, "configure_logging", lambda **_kwargs: None)
    monkeypatch.setattr(cli_main, "set_headless", lambda _x: None)
    monkeypatch.setattr(cli_main, "ensure_profile_claim", lambda *_a, **_k: None)
    reset_process_role_for_testing()

    built: dict = {}
    real_create = server_module.create_mcp_server

    def create(**kwargs):
        mcp = real_create(**kwargs)
        monkeypatch.setattr(
            mcp, "run", lambda **run_kwargs: built.update(run=run_kwargs)
        )
        built["mcp"] = mcp
        return mcp

    monkeypatch.setattr(cli_main, "create_mcp_server", create)
    cli_main.main([])
    return built["mcp"], built["run"]


def _app(mcp: FastMCP, run: dict):
    assert run["host_origin_protection"] is True
    return mcp.http_app(
        path=run["path"],
        host_origin_protection=True,
        stateless_http=run["stateless_http"],
        allowed_origins=run.get("allowed_origins"),
    )


@pytest.fixture
def client_for():
    def make(app):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        )

    return make


async def test_mcp_without_a_token_is_refused(monkeypatch, tmp_path, client_for):
    mcp, run = _serve(monkeypatch, tmp_path)

    async with client_for(_app(mcp, run)) as client:
        response = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            headers={"Accept": "application/json, text/event-stream"},
        )

    assert response.status_code == 401
    assert "resource_metadata" in response.headers["www-authenticate"]


async def test_only_listed_redirect_uris_register(monkeypatch, tmp_path, client_for):
    mcp, run = _serve(monkeypatch, tmp_path)
    body = {
        "client_name": "x",
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
    }

    async with client_for(_app(mcp, run)) as client:
        evil = await client.post(
            "/register", json={**body, "redirect_uris": ["https://evil.example/cb"]}
        )
        claude = await client.post(
            "/register",
            json={
                **body,
                "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
            },
        )

    assert evil.status_code == 400
    assert claude.status_code == 201


async def test_the_consent_form_origin_is_trusted(monkeypatch, tmp_path, client_for):
    mcp, run = _serve(monkeypatch, tmp_path)

    async with client_for(_app(mcp, run)) as client:
        ours = await client.post("/consent", headers={"Origin": _BASE})
        foreign = await client.post(
            "/consent", headers={"Origin": "https://evil.example"}
        )

    assert ours.status_code != 403
    assert foreign.status_code == 403


def test_the_audit_log_is_installed_in_the_auth_root(monkeypatch, tmp_path):
    mcp, _run = _serve(monkeypatch, tmp_path)

    audits = [m for m in mcp.middleware if isinstance(m, AuditLogMiddleware)]
    assert len(audits) == 1
    assert (tmp_path / ".linkedin-mcp" / "audit.jsonl").is_file()


def test_the_signing_key_survives_a_restart(monkeypatch, tmp_path):
    key_file = tmp_path / ".linkedin-mcp" / "oauth" / "jwt-signing-key"

    first, _ = _serve(monkeypatch, tmp_path)
    written = key_file.read_text()
    second, _ = _serve(monkeypatch, tmp_path)

    assert key_file.read_text() == written
    assert isinstance(first.auth, AllowlistedAzureProvider)
    assert isinstance(second.auth, AllowlistedAzureProvider)
    assert first.auth._jwt_signing_key == second.auth._jwt_signing_key
