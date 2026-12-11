"""MCP Server implementation for Configuration MCP Server component.

This module provides an MCP (Model Context Protocol) server that exposes
the config_mcp API functionality as MCP tools, allowing AI assistants to
interact directly with Home Assistant dashboards, entities, devices, etc.

Tools are registered using the @mcp_tool decorator in the tools/ package,
making it easy to add new tools without modifying this file.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from homeassistant.core import HomeAssistant

from .const import (
    DEFAULT_OPTIONS,
    DOMAIN,
    MCP_SERVER_NAME,
    MCP_SERVER_VERSION,
)
from .mcp_registry import get_registered_tools, call_tool as registry_call_tool

_LOGGER = logging.getLogger(__name__)


def get_config_options(hass: HomeAssistant) -> dict[str, Any]:
    """Get the current configuration options for config_mcp.

    Args:
        hass: Home Assistant instance

    Returns:
        Configuration options dict, merged with defaults
    """
    options = DEFAULT_OPTIONS.copy()

    # Get options from config entry
    if DOMAIN in hass.data:
        for entry_id in hass.data[DOMAIN]:
            for entry in hass.config_entries.async_entries(DOMAIN):
                if entry.entry_id == entry_id:
                    options.update(entry.options)
                    break

    return options


def check_permission(hass: HomeAssistant, permission: str) -> bool:
    """Check if a specific permission is enabled.

    Args:
        hass: Home Assistant instance
        permission: The permission key to check

    Returns:
        True if permitted, False otherwise
    """
    options = get_config_options(hass)
    return options.get(permission, False)


# Protocol revisions this endpoint answers. The client's requested revision is
# echoed back when it is one of these; otherwise the newest is offered.
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")

# JSON-RPC error codes
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


def _ensure_tools_registered() -> None:
    """Register the tools if startup did not (it normally does)."""
    from .mcp_registry import tool_count as get_tool_count

    if get_tool_count() == 0:
        _LOGGER.warning("MCP tools were not pre-registered, registering now (may block)")
        from .tools import register_all_tools

        register_all_tools()


def list_tools() -> list[dict[str, Any]]:
    """Return the registered tools in MCP wire format."""
    _ensure_tools_registered()
    return [
        {
            "name": tool_def.name,
            "description": tool_def.description,
            "inputSchema": tool_def.schema,
        }
        for tool_def in get_registered_tools()
    ]


async def call_tool(hass: HomeAssistant, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Run a tool and return an MCP CallToolResult in wire format."""
    _ensure_tools_registered()
    is_error = False
    try:
        result = await registry_call_tool(
            hass=hass,
            name=name,
            arguments=arguments,
            check_permission=check_permission,
        )
    except PermissionError as e:
        _LOGGER.warning("Permission denied for MCP tool %s: %s", name, e)
        result, is_error = {"error": str(e)}, True
    except ValueError as e:
        _LOGGER.warning("Invalid request for MCP tool %s: %s", name, e)
        result, is_error = {"error": str(e)}, True
    except Exception as e:  # noqa: BLE001 - reported to the client
        _LOGGER.exception("Error handling MCP tool call %s: %s", name, e)
        result, is_error = {"error": str(e)}, True
    return {
        "content": [{"type": "text", "text": json.dumps(result, default=str)}],
        "isError": is_error,
    }


async def handle_jsonrpc(hass: HomeAssistant, message: dict[str, Any]) -> dict[str, Any] | None:
    """Answer one JSON-RPC message of the MCP protocol (stateless).

    The endpoint is stateless - every POST carries one message - so the MCP
    methods it serves are answered directly rather than through the MCP SDK's
    session machinery. That keeps this integration independent of the ``mcp``
    package, whose server API changed incompatibly in 2.0 and which Home
    Assistant pins for its own mcp_server integration.

    Returns the response object, or None for a notification.
    """
    method = message.get("method")
    params = message.get("params") or {}
    if "id" not in message:
        # Notifications (notifications/initialized, cancelled, ...) need no reply.
        return None

    def ok(result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}

    def err(code: int, text: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": message["id"], "error": {"code": code, "message": text}}

    if method == "initialize":
        requested = params.get("protocolVersion")
        version = (
            requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[-1]
        )
        return ok(
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": MCP_SERVER_NAME, "version": MCP_SERVER_VERSION},
            }
        )
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": list_tools()})
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str):
            return err(INVALID_PARAMS, "tools/call needs a tool name")
        return ok(await call_tool(hass, name, params.get("arguments") or {}))
    if method == "resources/list":
        return ok({"resources": []})
    if method == "resources/templates/list":
        return ok({"resourceTemplates": []})
    if method == "prompts/list":
        return ok({"prompts": []})
    return err(METHOD_NOT_FOUND, f"Method not found: {method}")
