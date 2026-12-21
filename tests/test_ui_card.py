"""The MCP Apps card: served as a ``ui://`` resource and named by its tool.

Nothing here calls a LinkedIn tool. Listing tools and reading the resource
never start the browser.
"""

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastmcp import Client, FastMCP
from fastmcp.apps import AppConfig
from fastmcp.server.providers.proxy import ProxyClient

from linkedin_mcp_server.config.schema import AppConfig as ServerConfig
from linkedin_mcp_server.daemon_proxy import DaemonProxyBackend
from linkedin_mcp_server.server import ServerRole, create_mcp_server
from linkedin_mcp_server.server_role import reset_process_role_for_testing
from linkedin_mcp_server.ui import CARD_URI, card_html

MCP_APP_MIME = "text/html;profile=mcp-app"


@pytest.fixture(autouse=True)
def _fresh_role():
    reset_process_role_for_testing()
    yield
    reset_process_role_for_testing()


class _BackendReaching(DaemonProxyBackend):
    """A proxy backend whose client reaches an in-process owner."""

    def __init__(self, owner: FastMCP) -> None:
        attachment = MagicMock(name="attachment")
        attachment.descriptor.url = "http://127.0.0.1:1/mcp"
        attachment.token = "a-token"
        super().__init__(
            attachment=attachment,
            auth_root=Path("/nonexistent"),
            profile=Path("/nonexistent/profile"),
            config=ServerConfig(),
        )
        self._owner = owner

    def open_client(self, *, timeout: float) -> ProxyClient:
        return ProxyClient(self._owner)


def _owner_with_card() -> FastMCP:
    owner = FastMCP("owner")

    # A copy that differs from the proxy's, so a read that reached the owner
    # would be caught: the proxy must answer from its own copy, because reads
    # are not covered by the owner-recovery middleware (`daemon_proxy`).
    @owner.resource(CARD_URI)
    def owner_card() -> str:
        return "<!DOCTYPE html><p>the owner's copy</p>"

    @owner.tool(app=AppConfig(resource_uri=CARD_URI))
    async def get_my_profile() -> dict[str, str]:
        return {"served": "by the owner"}

    return owner


async def _assert_serves_the_card(mcp: FastMCP) -> None:
    async with Client(mcp) as client:
        tools = {tool.name: tool for tool in (await client.list_tools_mcp()).tools}
        meta = tools["get_my_profile"].meta or {}
        assert meta.get("ui", {}).get("resourceUri") == CARD_URI

        listed = [
            r
            for r in (await client.list_resources_mcp()).resources
            if str(r.uri) == CARD_URI
        ]
        assert len(listed) == 1
        assert listed[0].mimeType == MCP_APP_MIME

        read = (await client.read_resource_mcp(CARD_URI)).contents
        assert len(read) == 1
        assert read[0].mimeType == MCP_APP_MIME
        assert getattr(read[0], "text", "") == card_html()


async def test_direct_server_serves_the_card_and_names_it_on_get_my_profile():
    await _assert_serves_the_card(create_mcp_server())


async def test_proxy_serves_one_card_and_forwards_the_tool_meta(monkeypatch):
    # Desktop reaches the tools through a stdio proxy in front of the daemon
    # owner. The card must survive that hop: the tool's `_meta.ui` forwarded,
    # the resource listed once although both processes register it, and read
    # from the proxy's own copy.
    proxy = create_mcp_server(
        role=ServerRole.PROXY, proxy_backend=_BackendReaching(_owner_with_card())
    )
    await _assert_serves_the_card(proxy)


@pytest.mark.parametrize(
    "tool_name",
    [
        "get_my_profile",
        "get_person_profile",
        "get_company_profile",
        "search_people",
        "search_companies",
        "search_sales_navigator_leads",
        "search_sales_navigator_accounts",
        "get_sales_navigator_account_list",
        "get_sales_navigator_lead_list",
        "get_inbox",
        "search_conversations",
        "get_sales_navigator_inbox",
        "search_sales_navigator_conversations",
        "get_unified_inbox",
        "get_unified_conversation",
    ],
)
async def test_tool_names_the_card(tool_name):
    async with Client(create_mcp_server()) as client:
        tools = {tool.name: tool for tool in (await client.list_tools_mcp()).tools}
    meta = tools[tool_name].meta or {}
    assert meta.get("ui", {}).get("resourceUri") == CARD_URI


def test_card_is_self_contained():
    html = card_html()
    assert html.lstrip().lower().startswith("<!doctype html>")
    # The host's default CSP is `default-src 'none'`: anything fetched from the
    # network would be blocked, so nothing may be.
    loads = re.findall(
        r"""(?:src|href)\s*=\s*["']?\s*(?:https?:)?//""", html, flags=re.IGNORECASE
    )
    assert loads == []
    assert re.search(r"@import|url\(\s*['\"]?(?:https?:)?//", html) is None
    for method in (
        "ui/initialize",
        "ui/notifications/initialized",
        "ui/notifications/tool-result",
        "ui/open-link",
        "ui/notifications/size-changed",
    ):
        assert f'"{method}"' in html
