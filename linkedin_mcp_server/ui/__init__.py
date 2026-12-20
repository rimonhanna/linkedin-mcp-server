"""Interactive result cards for hosts that support the MCP Apps extension.

A host that supports the extension renders the ``ui://`` resource a tool names
in ``_meta.ui.resourceUri`` and pushes the tool's result into it. Every other
client ignores both and reads the tool's text result, which is unchanged.
"""

from importlib.resources import files

from fastmcp import FastMCP

CARD_URI = "ui://linkedin/card.html"


def card_html() -> str:
    """The card document, shipped as package data (see pyproject.toml)."""
    return files(__package__).joinpath("card.html").read_text(encoding="utf-8")


def register_ui_resources(mcp: FastMCP) -> None:
    """Serve the card. Static, so every role serves it from its own copy."""

    @mcp.resource(
        CARD_URI,
        name="linkedin_card",
        title="LinkedIn result card",
        description="Renders a LinkedIn tool result as a readable card.",
    )
    def linkedin_card() -> str:
        return card_html()
