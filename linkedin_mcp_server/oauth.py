"""Microsoft sign-in for the HTTP transport, restricted to an email allowlist.

FastMCP's ``AzureProvider`` is an OAuth proxy: clients register with this
server, are sent to Microsoft to sign in, and get a token this server issued.
Everything it keeps (client registrations, the upstream tokens behind each
issued token, and the key that signs them) lives in ``<auth root>/oauth/``, the
directory Docker mounts as a volume, so a restart does not make every client
register again.

That directory is a sibling of ``auth-probe.json`` and deliberately not one of
``session_state._auth_state_targets``: rotating or clearing the LinkedIn
session leaves it alone, because who may use the server has nothing to do with
which LinkedIn session it holds. Nothing here moves or deletes a path; it only
creates this directory and the files inside it.
"""

from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.jwt_issuer import derive_jwt_key
from fastmcp.server.auth.providers.azure import AzureProvider
from key_value.aio.stores.filetree import (
    FileTreeStore,
    FileTreeV1CollectionSanitizationStrategy,
    FileTreeV1KeySanitizationStrategy,
)
from key_value.aio.wrappers.encryption import FernetEncryptionWrapper

from linkedin_mcp_server.common_utils import secure_mkdir
from linkedin_mcp_server.config.schema import AppConfig
from linkedin_mcp_server.session_state import auth_root_dir, canonical

logger = logging.getLogger(__name__)

#: Claims that name the signed-in user, in the order they are trusted. ``email``
#: is an optional claim the app registration has to add; ``preferred_username``
#: is in every v2 access token and is the UPN for an organisational account.
EMAIL_CLAIMS: tuple[str, ...] = ("email", "preferred_username", "upn")

_SIGNING_KEY_FILE = "jwt-signing-key"
_STORE_DIR = "store"


def user_email(claims: dict[str, Any] | None) -> str | None:
    """The first claim in EMAIL_CLAIMS that holds an address, lower-cased."""
    for name in EMAIL_CLAIMS:
        value = (claims or {}).get(name)
        if isinstance(value, str) and "@" in value:
            return value.strip().lower()
    return None


def oauth_state_dir(config: AppConfig) -> Path:
    """``<auth root>/oauth``: canonical, so a symlinked profile resolves once."""
    return auth_root_dir(canonical(Path(config.browser.user_data_dir))) / "oauth"


def default_audit_log_path(config: AppConfig) -> Path:
    return auth_root_dir(canonical(Path(config.browser.user_data_dir))) / "audit.jsonl"


def _generated_signing_key(state_dir: Path) -> bytes:
    """Read the key generated on first start, or generate it now.

    Generated rather than derived from the client secret, which is FastMCP's
    default: Azure secrets expire and get rotated, and a key derived from one
    would sign every client out and orphan the encrypted store each time.
    """
    path = state_dir / _SIGNING_KEY_FILE
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        material = path.read_text(encoding="utf-8").strip()
        if not material:
            raise RuntimeError(f"{path} is empty; delete it to generate a new key")
    else:
        material = secrets.token_urlsafe(48)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(material)
    return derive_jwt_key(
        high_entropy_material=material, salt="linkedin-mcp-oauth-jwt-signing-key"
    )


def _encrypted_store(state_dir: Path, signing_key: bytes) -> FernetEncryptionWrapper:
    store_dir = state_dir / _STORE_DIR
    secure_mkdir(store_dir)
    return FernetEncryptionWrapper(
        key_value=FileTreeStore(
            data_directory=store_dir,
            key_sanitization_strategy=FileTreeV1KeySanitizationStrategy(store_dir),
            collection_sanitization_strategy=FileTreeV1CollectionSanitizationStrategy(
                store_dir
            ),
        ),
        fernet=Fernet(
            key=derive_jwt_key(
                high_entropy_material=signing_key.decode(),
                salt="linkedin-mcp-oauth-storage-encryption-key",
            )
        ),
        # A changed signing key makes old entries unreadable; treat them as
        # absent, which costs a re-registration rather than a crash.
        raise_on_decryption_error=False,
    )


class AllowlistedAzureProvider(AzureProvider):
    """``AzureProvider`` that admits only the listed email addresses.

    Checked in ``load_access_token``, which every authenticated request goes
    through (``verify_token`` delegates to it), so a token issued before an
    address was removed stops working on its next request rather than when it
    expires.
    """

    def __init__(self, *, allowed_emails: frozenset[str], **kwargs: Any) -> None:
        if not allowed_emails:
            raise ValueError("An empty allowlist would admit nobody, or everybody")
        super().__init__(**kwargs)
        self._allowed_emails = frozenset(email.lower() for email in allowed_emails)

    async def load_access_token(self, token: str) -> AccessToken | None:
        access = await super().load_access_token(token)
        # The proxy hands back what its JWT verifier built, which is FastMCP's
        # claims-carrying subclass. Anything else has no claims to check.
        if not isinstance(access, AccessToken):
            return None
        email = user_email(access.claims)
        if email is None or email not in self._allowed_emails:
            logger.warning(
                "Refused a signed-in request from %s: not in OAUTH_ALLOWED_EMAILS",
                email or "an account whose token names no email",
            )
            return None
        return access


def build_oauth_provider(config: AppConfig) -> AllowlistedAzureProvider:
    """The provider ``config`` describes; call only once validate() passed."""
    server = config.server
    assert server.oauth_provider == "azure"
    assert server.azure_client_id and server.azure_tenant_id and server.oauth_base_url
    state_dir = oauth_state_dir(config)
    secure_mkdir(state_dir)
    signing_key: str | bytes
    if server.oauth_jwt_signing_key:
        signing_key = server.oauth_jwt_signing_key
        store_key = derive_jwt_key(
            low_entropy_material=signing_key, salt="linkedin-mcp-oauth-jwt-signing-key"
        )
    else:
        signing_key = store_key = _generated_signing_key(state_dir)
    return AllowlistedAzureProvider(
        allowed_emails=server.oauth_allowed_emails,
        client_id=server.azure_client_id,
        client_secret=server.azure_client_secret,
        tenant_id=server.azure_tenant_id,
        required_scopes=list(server.azure_required_scopes),
        # Asked of Microsoft so the access token names the user; not
        # advertised to clients and not checked on the token.
        additional_authorize_scopes=["openid", "profile", "email"],
        base_url=server.oauth_base_url,
        client_storage=_encrypted_store(state_dir, store_key),
        jwt_signing_key=signing_key,
    )
