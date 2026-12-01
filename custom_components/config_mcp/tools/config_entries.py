"""MCP Tools for integration config entries and their setup and options flows.

These are the same steps as Settings > Devices & services: add an integration,
accept a discovered device, open an integration's options, reload or delete it.
A flow is a series of forms; each tool returns the next form (its fields as a
serialised schema) until the flow creates an entry or aborts.

Listing config entries is gated by discovery_integrations. Everything that
changes something is gated by config_entries_manage and is admin-only.
"""

from __future__ import annotations

import logging
from typing import Any

import voluptuous_serialize

from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData, UnknownFlow
from homeassistant.helpers import config_validation as cv

from ..const import CONF_CONFIG_ENTRIES_MANAGE, CONF_DISCOVERY_INTEGRATIONS
from ..mcp_registry import mcp_tool

_LOGGER = logging.getLogger(__name__)


def _entry_dict(entry: config_entries.ConfigEntry, include_options: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "entry_id": entry.entry_id,
        "domain": entry.domain,
        "title": entry.title,
        "state": entry.state.value,
        "source": entry.source,
        "disabled_by": entry.disabled_by,
        "supports_options": entry.supports_options,
        "reason": entry.reason,
    }
    if include_options:
        data["options"] = dict(entry.options)
        # Entry data can hold passwords and tokens: show the keys, never the values.
        data["data_keys"] = sorted(entry.data)
    return data


def _get_entry(hass: HomeAssistant, entry_id: str) -> config_entries.ConfigEntry:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None:
        raise ValueError(f"Config entry '{entry_id}' not found (use ha_list_config_entries)")
    return entry


def _flow_result(result: dict[str, Any]) -> dict[str, Any]:
    """Turn a flow result into JSON: the form's fields, errors, or the outcome."""
    out: dict[str, Any] = {
        "type": str(result["type"]),
        "flow_id": result.get("flow_id"),
        "handler": result.get("handler"),
        "step_id": result.get("step_id"),
    }
    schema = result.get("data_schema")
    if schema is not None:
        out["data_schema"] = voluptuous_serialize.convert(schema, custom_serializer=cv.custom_serializer)
    for key in ("errors", "description_placeholders", "menu_options", "reason", "title", "description", "last_step"):
        if result.get(key) is not None:
            out[key] = result[key]
    if result["type"] == FlowResultType.CREATE_ENTRY:
        entry = result.get("result")
        if isinstance(entry, config_entries.ConfigEntry):
            out["entry"] = _entry_dict(entry)
    if result["type"] == FlowResultType.MENU:
        out["hint"] = "Continue with user_input {\"next_step_id\": <one of menu_options>}"
    return out


# =============================================================================
# Config entries
# =============================================================================

@mcp_tool(
    name="ha_list_config_entries",
    description=(
        "List integration config entries (each configured integration instance, including "
        "UI-made helpers such as groups and templates) with entry_id, title, state and whether "
        "it has options. Filter by domain."
    ),
    schema={
        "type": "object",
        "properties": {"domain": {"type": "string", "description": "Only this integration, e.g. 'group'"}},
        "required": [],
    },
    permission=CONF_DISCOVERY_INTEGRATIONS,
)
async def list_config_entries(hass: HomeAssistant, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """List config entries."""
    entries = hass.config_entries.async_entries(arguments.get("domain"))
    return [_entry_dict(e) for e in entries]


@mcp_tool(
    name="ha_get_config_entry",
    description=(
        "Get one config entry with its options (for a UI group, its member entities). "
        "The entry's stored data is not shown, only its keys, because it can hold credentials."
    ),
    schema={
        "type": "object",
        "properties": {"entry_id": {"type": "string"}},
        "required": ["entry_id"],
    },
    permission=CONF_DISCOVERY_INTEGRATIONS,
)
async def get_config_entry(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Get a config entry with options."""
    return _entry_dict(_get_entry(hass, arguments["entry_id"]), include_options=True)


@mcp_tool(
    name="ha_reload_config_entry",
    description="Reload an integration's config entry (as the Reload menu item does).",
    schema={
        "type": "object",
        "properties": {"entry_id": {"type": "string"}},
        "required": ["entry_id"],
    },
    permission=CONF_CONFIG_ENTRIES_MANAGE,
)
async def reload_config_entry(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Reload a config entry."""
    entry = _get_entry(hass, arguments["entry_id"])
    ok = await hass.config_entries.async_reload(entry.entry_id)
    return {"reloaded": ok, "entry": _entry_dict(entry)}


@mcp_tool(
    name="ha_delete_config_entry",
    description=(
        "Delete an integration's config entry, removing that integration instance and its "
        "devices and entities. Cannot be undone; the integration must be set up again to get it back."
    ),
    schema={
        "type": "object",
        "properties": {"entry_id": {"type": "string"}},
        "required": ["entry_id"],
    },
    permission=CONF_CONFIG_ENTRIES_MANAGE,
)
async def delete_config_entry(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Delete a config entry."""
    entry = _get_entry(hass, arguments["entry_id"])
    result = await hass.config_entries.async_remove(entry.entry_id)
    return {"deleted": entry.entry_id, "title": entry.title, "domain": entry.domain, **result}


# =============================================================================
# Setup flows: add an integration, accept a discovered device
# =============================================================================

@mcp_tool(
    name="ha_list_config_flows",
    description=(
        "List setup flows in progress, including devices Home Assistant has discovered and "
        "is waiting to add (Settings > Devices & services > Discovered). Continue one with "
        "ha_config_flow_step."
    ),
    permission=CONF_DISCOVERY_INTEGRATIONS,
)
async def list_config_flows(hass: HomeAssistant, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """List config flows in progress."""
    flows = []
    for flow in hass.config_entries.flow.async_progress():
        context = flow.get("context") or {}
        flows.append({
            "flow_id": flow["flow_id"],
            "handler": flow["handler"],
            "step_id": flow.get("step_id"),
            "source": context.get("source"),
            "title_placeholders": context.get("title_placeholders"),
        })
    return flows


@mcp_tool(
    name="ha_start_config_flow",
    description=(
        "Start adding an integration (as Add integration does). Returns the first form; "
        "fill it in with ha_config_flow_step."
    ),
    schema={
        "type": "object",
        "properties": {"domain": {"type": "string", "description": "Integration domain, e.g. 'meross_lan'"}},
        "required": ["domain"],
    },
    permission=CONF_CONFIG_ENTRIES_MANAGE,
)
async def start_config_flow(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Start a user config flow."""
    result = await hass.config_entries.flow.async_init(
        arguments["domain"], context={"source": config_entries.SOURCE_USER}
    )
    return _flow_result(result)


@mcp_tool(
    name="ha_config_flow_step",
    description=(
        "Submit a setup flow's current form (or confirm a discovered device with {}). "
        "user_input keys are the field names in data_schema; for a menu send "
        "{\"next_step_id\": ...}. Returns the next form, the created entry, or the abort reason."
    ),
    schema={
        "type": "object",
        "properties": {
            "flow_id": {"type": "string"},
            "user_input": {"type": "object", "description": "Form values; {} to confirm"},
        },
        "required": ["flow_id"],
    },
    permission=CONF_CONFIG_ENTRIES_MANAGE,
)
async def config_flow_step(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Advance a config flow."""
    try:
        result = await hass.config_entries.flow.async_configure(
            arguments["flow_id"], arguments.get("user_input") or {}
        )
    except UnknownFlow as err:
        raise ValueError(f"Flow '{arguments['flow_id']}' not found or already finished") from err
    except InvalidData as err:
        raise ValueError(f"Form rejected: {err} (errors: {err.schema_errors})") from err
    return _flow_result(result)


@mcp_tool(
    name="ha_abort_config_flow",
    description="Cancel a setup flow, or ignore a discovered device for now.",
    schema={
        "type": "object",
        "properties": {"flow_id": {"type": "string"}},
        "required": ["flow_id"],
    },
    permission=CONF_CONFIG_ENTRIES_MANAGE,
)
async def abort_config_flow(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Abort a config flow."""
    try:
        hass.config_entries.flow.async_abort(arguments["flow_id"])
    except UnknownFlow as err:
        raise ValueError(f"Flow '{arguments['flow_id']}' not found") from err
    return {"aborted": arguments["flow_id"]}


# =============================================================================
# Options flows: an integration's Configure button
# =============================================================================

@mcp_tool(
    name="ha_start_options_flow",
    description=(
        "Open an integration's options (its Configure button), e.g. a UI group's members. "
        "Returns the first form with the current values as defaults; submit it with "
        "ha_options_flow_step."
    ),
    schema={
        "type": "object",
        "properties": {"entry_id": {"type": "string"}},
        "required": ["entry_id"],
    },
    permission=CONF_CONFIG_ENTRIES_MANAGE,
)
async def start_options_flow(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Start an options flow."""
    entry = _get_entry(hass, arguments["entry_id"])
    if not entry.supports_options:
        raise ValueError(f"'{entry.title}' ({entry.domain}) has no options")
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return _flow_result(result)


@mcp_tool(
    name="ha_options_flow_step",
    description=(
        "Submit an options flow's current form. user_input keys are the field names in "
        "data_schema; fields left out keep the defaults only if the form gives them one."
    ),
    schema={
        "type": "object",
        "properties": {
            "flow_id": {"type": "string"},
            "user_input": {"type": "object"},
        },
        "required": ["flow_id"],
    },
    permission=CONF_CONFIG_ENTRIES_MANAGE,
)
async def options_flow_step(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Advance an options flow."""
    try:
        result = await hass.config_entries.options.async_configure(
            arguments["flow_id"], arguments.get("user_input") or {}
        )
    except UnknownFlow as err:
        raise ValueError(f"Options flow '{arguments['flow_id']}' not found or already finished") from err
    except InvalidData as err:
        raise ValueError(f"Form rejected: {err} (errors: {err.schema_errors})") from err
    return _flow_result(result)
