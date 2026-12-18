"""Sign-in fails closed: half a configuration never starts, and only listed
addresses get through."""

import logging

import pytest
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.providers.azure import AzureProvider
from key_value.aio.stores.memory import MemoryStore

from linkedin_mcp_server.config.loaders import load_config
from linkedin_mcp_server import oauth
from linkedin_mcp_server.config.schema import (
    DEFAULT_OAUTH_REDIRECT_URIS,
    ConfigurationError,
)
from linkedin_mcp_server.oauth import AllowlistedAzureProvider, user_email

_HTTP = ["--transport", "streamable-http"]


def _provider() -> AllowlistedAzureProvider:
    return AllowlistedAzureProvider(
        allowed_emails=frozenset({"alice@example.com"}),
        client_id="client",
        client_secret="secret",
        tenant_id="11111111-2222-3333-4444-555555555555",
        required_scopes=["access_as_user"],
        base_url="https://mcp.example.com",
        client_storage=MemoryStore(),
    )


def _upstream_returns(monkeypatch, claims: dict) -> None:
    async def load(self, token):
        return AccessToken(token=token, client_id="c", scopes=[], claims=claims)

    monkeypatch.setattr(AzureProvider, "load_access_token", load)


@pytest.mark.parametrize(
    "claims",
    [
        {"preferred_username": "Alice@Example.COM"},
        {"upn": "ALICE@example.com", "preferred_username": "other@example.com"},
        {"email": "alice@example.com", "xms_edov": True},
    ],
)
async def test_a_listed_email_is_admitted_whatever_its_case(monkeypatch, claims):
    _upstream_returns(monkeypatch, claims)

    access = await _provider().load_access_token("token")

    assert access is not None
    assert access.claims == claims


@pytest.mark.parametrize(
    "claims",
    [
        # A guest who set their mail attribute to a listed address.
        {"email": "alice@example.com", "upn": "x_evil.com#EXT#@tenant.onmicrosoft.com"},
        {"email": "alice@example.com", "xms_edov": True, "upn": "mallory@example.com"},
        # Unverified email and nothing else.
        {"email": "alice@example.com"},
        {"email": "alice@example.com", "xms_edov": False},
    ],
)
async def test_an_unverified_email_claim_never_admits(monkeypatch, claims):
    _upstream_returns(monkeypatch, claims)

    assert await _provider().load_access_token("token") is None


async def test_an_unlisted_email_is_refused_and_named(monkeypatch, caplog):
    _upstream_returns(monkeypatch, {"preferred_username": "mallory@example.com"})

    with caplog.at_level(logging.WARNING, logger="linkedin_mcp_server.oauth"):
        access = await _provider().load_access_token("token")

    assert access is None
    refusals = [r for r in caplog.records if "mallory@example.com" in r.getMessage()]
    assert len(refusals) == 1


async def test_a_token_naming_no_email_is_refused(monkeypatch):
    _upstream_returns(monkeypatch, {"sub": "abc", "name": "alice@example.com"})

    assert await _provider().load_access_token("token") is None


def test_the_tenant_verified_claim_comes_first():
    claims = {"upn": "b@x.com", "email": "a@x.com", "xms_edov": True}
    assert user_email(claims) == "b@x.com"


def _azure_env(monkeypatch, **overrides: str) -> None:
    env = {
        "OAUTH_PROVIDER": "azure",
        "AZURE_CLIENT_ID": "client",
        "AZURE_CLIENT_SECRET": "secret",
        "AZURE_TENANT_ID": "11111111-2222-3333-4444-555555555555",
        "OAUTH_BASE_URL": "https://mcp.example.com/",
        "OAUTH_ALLOWED_EMAILS": " Alice@Example.com, bob@example.com ,",
    }
    env.update(overrides)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def test_a_complete_configuration_loads(monkeypatch):
    _azure_env(monkeypatch)

    server = load_config(_HTTP).server

    assert server.oauth_provider == "azure"
    assert server.oauth_allowed_emails == {"alice@example.com", "bob@example.com"}
    assert server.oauth_base_url == "https://mcp.example.com"
    assert "secret" not in repr(server)


@pytest.mark.parametrize("allowlist", ["", " , "])
def test_a_provider_without_an_allowlist_does_not_start(monkeypatch, allowlist):
    _azure_env(monkeypatch, OAUTH_ALLOWED_EMAILS=allowlist)

    with pytest.raises(ConfigurationError, match="OAUTH_ALLOWED_EMAILS"):
        load_config(_HTTP)


@pytest.mark.parametrize(
    "missing", ["AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET", "OAUTH_BASE_URL"]
)
def test_a_provider_missing_a_credential_does_not_start(monkeypatch, missing):
    _azure_env(monkeypatch)
    monkeypatch.delenv(missing)

    with pytest.raises(ConfigurationError, match=missing):
        load_config(_HTTP)


def test_a_provider_on_stdio_does_not_start(monkeypatch):
    _azure_env(monkeypatch)

    with pytest.raises(ConfigurationError, match="streamable-http"):
        load_config(["--transport", "stdio"])


def test_the_login_runs_with_the_servers_environment(monkeypatch):
    """`docker compose run ... --login` keeps the compose file's OAUTH_* set."""
    _azure_env(monkeypatch)

    assert load_config(["--login"]).server.oauth_provider == "azure"


def test_a_misspelt_provider_does_not_start(monkeypatch):
    _azure_env(monkeypatch, OAUTH_PROVIDER="entra")

    with pytest.raises(ConfigurationError, match="OAUTH_PROVIDER"):
        load_config(_HTTP)


def test_an_allowlist_without_a_provider_does_not_start(monkeypatch):
    monkeypatch.setenv("OAUTH_ALLOWED_EMAILS", "alice@example.com")

    with pytest.raises(ConfigurationError, match="without OAUTH_PROVIDER"):
        load_config(_HTTP)


def test_a_public_base_url_must_be_https(monkeypatch):
    _azure_env(monkeypatch, OAUTH_BASE_URL="http://mcp.example.com")

    with pytest.raises(ConfigurationError, match="https"):
        load_config(_HTTP)


@pytest.mark.parametrize(
    "tenant", ["common", "organizations", "consumers", "contoso.onmicrosoft.com"]
)
def test_a_tenant_that_is_not_a_guid_does_not_start(monkeypatch, tenant):
    _azure_env(monkeypatch, AZURE_TENANT_ID=tenant)

    with pytest.raises(ConfigurationError, match="GUID"):
        load_config(_HTTP)


def test_redirect_uris_default_to_claude_and_loopback(monkeypatch):
    _azure_env(monkeypatch)

    assert load_config(_HTTP).server.oauth_allowed_redirect_uris == (
        DEFAULT_OAUTH_REDIRECT_URIS
    )


def test_redirect_uris_can_be_replaced(monkeypatch):
    _azure_env(monkeypatch, OAUTH_ALLOWED_REDIRECT_URIS=" https://app.example/cb , ")

    assert load_config(_HTTP).server.oauth_allowed_redirect_uris == (
        "https://app.example/cb",
    )


def test_an_interrupted_key_write_leaves_no_key_file(tmp_path, monkeypatch):
    tmp_path = tmp_path / "oauth"
    tmp_path.mkdir()

    def crash(_n):
        raise KeyboardInterrupt

    monkeypatch.setattr(oauth.secrets, "token_urlsafe", crash)
    with pytest.raises(KeyboardInterrupt):
        oauth._generated_signing_key(tmp_path)

    assert list(tmp_path.iterdir()) == []

    monkeypatch.undo()
    first = oauth._generated_signing_key(tmp_path)
    assert oauth._generated_signing_key(tmp_path) == first
    assert [p.name for p in tmp_path.iterdir()] == ["jwt-signing-key"]


def test_sign_in_never_shares_a_server_with_the_owner_token():
    from linkedin_mcp_server.server import create_mcp_server
    from linkedin_mcp_server.server_role import (
        ServerRole,
        reset_process_role_for_testing,
    )

    reset_process_role_for_testing()
    with pytest.raises(ValueError, match="owner's token"):
        create_mcp_server(role=ServerRole.OWNER, auth_token="t" * 32, oauth=_provider())
