"""MCP Tools that change the area, floor, device and entity registries.

Rename devices and entities, move them between areas, hide or disable them,
and create, update or delete areas and floors. Everything here edits
Home Assistant's registries, the same data the Settings pages edit.

Gated by the registry_write option.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
    label_registry as lr,
)

from ..const import CONF_REGISTRY_WRITE
from ..mcp_registry import mcp_tool

_LOGGER = logging.getLogger(__name__)

_NULLABLE_STRING = {"type": ["string", "null"]}
_STRING_LIST = {"type": "array", "items": {"type": "string"}}


def _check_area(hass: HomeAssistant, area_id: str | None) -> None:
    if area_id is not None and ar.async_get(hass).async_get_area(area_id) is None:
        raise ValueError(f"Area '{area_id}' not found (use ha_list_areas or ha_create_area)")


def _check_floor(hass: HomeAssistant, floor_id: str | None) -> None:
    if floor_id is not None and fr.async_get(hass).async_get_floor(floor_id) is None:
        raise ValueError(f"Floor '{floor_id}' not found (use ha_list_floors or ha_create_floor)")


def _check_labels(hass: HomeAssistant, labels: list[str] | None) -> None:
    if not labels:
        return
    registry = lr.async_get(hass)
    missing = [label for label in labels if registry.async_get_label(label) is None]
    if missing:
        raise ValueError(f"Labels not found: {', '.join(missing)} (use ha_list_labels or ha_create_label)")


def _area_dict(area: ar.AreaEntry) -> dict[str, Any]:
    return {
        "id": area.id,
        "name": area.name,
        "floor_id": area.floor_id,
        "icon": area.icon,
        "aliases": sorted(area.aliases),
        "labels": sorted(area.labels),
    }


def _floor_dict(floor: fr.FloorEntry) -> dict[str, Any]:
    return {
        "id": floor.floor_id,
        "name": floor.name,
        "level": floor.level,
        "icon": floor.icon,
        "aliases": sorted(floor.aliases),
    }


def _device_dict(device: dr.DeviceEntry) -> dict[str, Any]:
    return {
        "id": device.id,
        "name": device.name,
        "name_by_user": device.name_by_user,
        "area_id": device.area_id,
        "labels": sorted(device.labels),
        "disabled_by": device.disabled_by,
        "manufacturer": device.manufacturer,
        "model": device.model,
    }


# HA 2026.11+ keeps a sentinel in entity aliases meaning "the entity's name
# is also an alias". Older versions have no such sentinel.
_COMPUTED_NAME = getattr(er, "COMPUTED_NAME", None)


def _entity_aliases(entry: er.RegistryEntry) -> list[str]:
    return sorted(a for a in entry.aliases if isinstance(a, str))


def _new_entity_aliases(entry: er.RegistryEntry, aliases: list[str]) -> Any:
    """Aliases in the form this HA version's entity registry expects."""
    wanted = list(dict.fromkeys(a for a in aliases if a))
    if _COMPUTED_NAME is None:
        return set(wanted)
    keep_name = _COMPUTED_NAME in entry.aliases
    return ([_COMPUTED_NAME] if keep_name else []) + wanted


def _entity_dict(entry: er.RegistryEntry) -> dict[str, Any]:
    return {
        "entity_id": entry.entity_id,
        "name": entry.name,
        "original_name": entry.original_name,
        "icon": entry.icon,
        "area_id": entry.area_id,
        "device_id": entry.device_id,
        "labels": sorted(entry.labels),
        "aliases": _entity_aliases(entry),
        "hidden_by": entry.hidden_by,
        "disabled_by": entry.disabled_by,
        "platform": entry.platform,
    }


# =============================================================================
# Areas
# =============================================================================

@mcp_tool(
    name="ha_create_area",
    description="Create an area (a room or zone). Returns the new area, including its area_id.",
    schema={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Area name, e.g. 'Downstairs Bathroom'"},
            "floor_id": {"type": "string", "description": "Floor to put the area on (from ha_list_floors)"},
            "icon": {"type": "string", "description": "Icon, e.g. 'mdi:shower'"},
            "aliases": {**_STRING_LIST, "description": "Other names for voice assistants"},
            "labels": {**_STRING_LIST, "description": "Label IDs (from ha_list_labels)"},
        },
        "required": ["name"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def create_area(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Create an area."""
    _check_floor(hass, arguments.get("floor_id"))
    _check_labels(hass, arguments.get("labels"))
    registry = ar.async_get(hass)
    if registry.async_get_area_by_name(arguments["name"]) is not None:
        raise ValueError(f"An area named '{arguments['name']}' already exists")
    area = registry.async_create(
        arguments["name"],
        floor_id=arguments.get("floor_id"),
        icon=arguments.get("icon"),
        aliases=set(arguments.get("aliases") or []),
        labels=set(arguments.get("labels") or []),
    )
    return _area_dict(area)


@mcp_tool(
    name="ha_update_area",
    description=(
        "Update an area: rename it, move it to another floor, change its icon, aliases or labels. "
        "Only the fields given change; pass null for floor_id or icon to clear them."
    ),
    schema={
        "type": "object",
        "properties": {
            "area_id": {"type": "string", "description": "Area ID (from ha_list_areas)"},
            "name": {"type": "string"},
            "floor_id": {**_NULLABLE_STRING, "description": "Floor ID, or null for no floor"},
            "icon": {**_NULLABLE_STRING, "description": "Icon, or null to clear"},
            "aliases": {**_STRING_LIST, "description": "Replaces the aliases"},
            "labels": {**_STRING_LIST, "description": "Replaces the labels"},
        },
        "required": ["area_id"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def update_area(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Update an area."""
    registry = ar.async_get(hass)
    area_id = arguments["area_id"]
    _check_area(hass, area_id)
    changes: dict[str, Any] = {}
    if "name" in arguments:
        changes["name"] = arguments["name"]
    if "floor_id" in arguments:
        _check_floor(hass, arguments["floor_id"])
        changes["floor_id"] = arguments["floor_id"]
    if "icon" in arguments:
        changes["icon"] = arguments["icon"]
    if "aliases" in arguments:
        changes["aliases"] = set(arguments["aliases"])
    if "labels" in arguments:
        _check_labels(hass, arguments["labels"])
        changes["labels"] = set(arguments["labels"])
    if not changes:
        raise ValueError("Nothing to change: give at least one of name, floor_id, icon, aliases, labels")
    return _area_dict(registry.async_update(area_id, **changes))


@mcp_tool(
    name="ha_delete_area",
    description=(
        "Delete an area. Devices and entities in it are not deleted; they are left without an area."
    ),
    schema={
        "type": "object",
        "properties": {"area_id": {"type": "string", "description": "Area ID (from ha_list_areas)"}},
        "required": ["area_id"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def delete_area(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Delete an area."""
    _check_area(hass, arguments["area_id"])
    ar.async_get(hass).async_delete(arguments["area_id"])
    return {"deleted": arguments["area_id"]}


# =============================================================================
# Floors
# =============================================================================

@mcp_tool(
    name="ha_create_floor",
    description="Create a floor. Returns the new floor, including its floor_id.",
    schema={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Floor name, e.g. 'Downstairs'"},
            "level": {"type": "integer", "description": "Level number: 0 ground, 1 first upstairs, -1 basement"},
            "icon": {"type": "string"},
            "aliases": _STRING_LIST,
        },
        "required": ["name"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def create_floor(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Create a floor."""
    registry = fr.async_get(hass)
    if registry.async_get_floor_by_name(arguments["name"]) is not None:
        raise ValueError(f"A floor named '{arguments['name']}' already exists")
    floor = registry.async_create(
        arguments["name"],
        level=arguments.get("level"),
        icon=arguments.get("icon"),
        aliases=set(arguments.get("aliases") or []),
    )
    return _floor_dict(floor)


@mcp_tool(
    name="ha_update_floor",
    description="Update a floor's name, level, icon or aliases. Only the fields given change.",
    schema={
        "type": "object",
        "properties": {
            "floor_id": {"type": "string", "description": "Floor ID (from ha_list_floors)"},
            "name": {"type": "string"},
            "level": {"type": ["integer", "null"]},
            "icon": _NULLABLE_STRING,
            "aliases": _STRING_LIST,
        },
        "required": ["floor_id"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def update_floor(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Update a floor."""
    floor_id = arguments["floor_id"]
    _check_floor(hass, floor_id)
    changes: dict[str, Any] = {k: arguments[k] for k in ("name", "level", "icon") if k in arguments}
    if "aliases" in arguments:
        changes["aliases"] = set(arguments["aliases"])
    if not changes:
        raise ValueError("Nothing to change: give at least one of name, level, icon, aliases")
    return _floor_dict(fr.async_get(hass).async_update(floor_id, **changes))


@mcp_tool(
    name="ha_delete_floor",
    description="Delete a floor. Its areas are kept and left without a floor.",
    schema={
        "type": "object",
        "properties": {"floor_id": {"type": "string", "description": "Floor ID (from ha_list_floors)"}},
        "required": ["floor_id"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def delete_floor(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Delete a floor."""
    _check_floor(hass, arguments["floor_id"])
    fr.async_get(hass).async_delete(arguments["floor_id"])
    return {"deleted": arguments["floor_id"]}


# =============================================================================
# Devices
# =============================================================================

@mcp_tool(
    name="ha_update_device",
    description=(
        "Rename a device, move it to an area, set its labels, or disable/enable it. "
        "Only the fields given change. name sets the user's name for the device (null restores "
        "the integration's name). Entities follow the device's area unless they have their own."
    ),
    schema={
        "type": "object",
        "properties": {
            "device_id": {"type": "string", "description": "Device ID (from ha_list_devices)"},
            "name": {**_NULLABLE_STRING, "description": "New name, or null to restore the original"},
            "area_id": {**_NULLABLE_STRING, "description": "Area ID, or null for no area"},
            "labels": {**_STRING_LIST, "description": "Replaces the labels"},
            "disabled": {"type": "boolean", "description": "true disables the device, false enables it"},
        },
        "required": ["device_id"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def update_device(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Update a device registry entry."""
    registry = dr.async_get(hass)
    device_id = arguments["device_id"]
    if registry.async_get(device_id) is None:
        raise ValueError(f"Device '{device_id}' not found")
    changes: dict[str, Any] = {}
    if "name" in arguments:
        changes["name_by_user"] = arguments["name"]
    if "area_id" in arguments:
        _check_area(hass, arguments["area_id"])
        changes["area_id"] = arguments["area_id"]
    if "labels" in arguments:
        _check_labels(hass, arguments["labels"])
        changes["labels"] = set(arguments["labels"])
    if "disabled" in arguments:
        changes["disabled_by"] = dr.DeviceEntryDisabler.USER if arguments["disabled"] else None
    if not changes:
        raise ValueError("Nothing to change: give at least one of name, area_id, labels, disabled")
    device = registry.async_update_device(device_id, **changes)
    return _device_dict(device)


# =============================================================================
# Entities
# =============================================================================

@mcp_tool(
    name="ha_update_entity",
    description=(
        "Rename an entity, change its entity_id or icon, put it in an area, set labels or "
        "voice aliases, or hide/disable it. Only the fields given change. name null restores the "
        "integration's name; area_id null makes the entity follow its device's area. Changing "
        "entity_id breaks automations, scripts and dashboards that use the old ID: check "
        "ha_get_entity_usage first. Only entities with a unique ID (in the entity registry) "
        "can be changed."
    ),
    schema={
        "type": "object",
        "properties": {
            "entity_id": {"type": "string", "description": "Current entity ID"},
            "name": {**_NULLABLE_STRING, "description": "New name, or null to restore the original"},
            "new_entity_id": {"type": "string", "description": "New entity ID in the same domain"},
            "icon": {**_NULLABLE_STRING, "description": "Icon, or null to restore the original"},
            "area_id": {**_NULLABLE_STRING, "description": "Area ID, or null to follow the device"},
            "labels": {**_STRING_LIST, "description": "Replaces the labels"},
            "aliases": {**_STRING_LIST, "description": "Replaces the voice aliases"},
            "hidden": {"type": "boolean", "description": "true hides the entity from auto-generated dashboards"},
            "disabled": {"type": "boolean", "description": "true disables the entity, false enables it"},
        },
        "required": ["entity_id"],
    },
    permission=CONF_REGISTRY_WRITE,
)
async def update_entity(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Update an entity registry entry."""
    registry = er.async_get(hass)
    entity_id = arguments["entity_id"]
    current = registry.async_get(entity_id)
    if current is None:
        raise ValueError(
            f"Entity '{entity_id}' is not in the entity registry (it has no unique ID), so it "
            "can only be changed where it is defined (YAML)"
        )
    changes: dict[str, Any] = {}
    for key in ("name", "icon"):
        if key in arguments:
            changes[key] = arguments[key]
    if "new_entity_id" in arguments:
        new_id = arguments["new_entity_id"]
        if new_id.split(".", 1)[0] != entity_id.split(".", 1)[0]:
            raise ValueError("new_entity_id must keep the same domain")
        if registry.async_is_registered(new_id) or hass.states.get(new_id) is not None:
            raise ValueError(f"Entity ID '{new_id}' is already in use")
        changes["new_entity_id"] = new_id
    if "area_id" in arguments:
        _check_area(hass, arguments["area_id"])
        changes["area_id"] = arguments["area_id"]
    if "labels" in arguments:
        _check_labels(hass, arguments["labels"])
        changes["labels"] = set(arguments["labels"])
    if "aliases" in arguments:
        changes["aliases"] = _new_entity_aliases(current, arguments["aliases"])
    if "hidden" in arguments:
        changes["hidden_by"] = er.RegistryEntryHider.USER if arguments["hidden"] else None
    if "disabled" in arguments:
        changes["disabled_by"] = er.RegistryEntryDisabler.USER if arguments["disabled"] else None
    if not changes:
        raise ValueError(
            "Nothing to change: give at least one of name, new_entity_id, icon, area_id, "
            "labels, aliases, hidden, disabled"
        )
    entry = registry.async_update_entity(entity_id, **changes)
    return _entity_dict(entry)


@mcp_tool(
    name="ha_remove_entity",
    description=(
        "Remove entities from the entity registry, the way Settings > Entities > Remove does. "
        "Only for entities their integration no longer provides: ones with no current state or "
        "a 'restored' state (left behind after a rename, an integration change or a removed "
        "device). Live entities are refused - disable them instead, or their integration would "
        "just add them back. Give entity_id, or entity_ids for several at once (max 500); each "
        "is checked on its own and the result lists removed and refused ones."
    ),
    schema={
        "type": "object",
        "properties": {
            "entity_id": {"type": "string", "description": "Entity ID to remove"},
            "entity_ids": {**_STRING_LIST, "description": "Several entity IDs to remove (max 500)"},
        },
    },
    permission=CONF_REGISTRY_WRITE,
)
async def remove_entity(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Remove orphaned entity registry entries."""
    ids = list(arguments.get("entity_ids") or [])
    if arguments.get("entity_id"):
        ids.insert(0, arguments["entity_id"])
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise ValueError("Give entity_id or entity_ids")
    if len(ids) > 500:
        raise ValueError("At most 500 entities per call")
    registry = er.async_get(hass)
    removed: list[str] = []
    refused: dict[str, str] = {}
    for entity_id in ids:
        entry = registry.async_get(entity_id)
        if entry is None:
            refused[entity_id] = "not in the entity registry"
            continue
        state = hass.states.get(entity_id)
        if state is not None and not state.attributes.get("restored"):
            refused[entity_id] = f"provided by its integration ({entry.platform}); disable it instead"
            continue
        registry.async_remove(entity_id)
        removed.append(entity_id)
    if len(ids) == 1 and refused:
        raise ValueError(f"Entity '{ids[0]}': {refused[ids[0]]}")
    return {"removed": removed, "refused": refused}
