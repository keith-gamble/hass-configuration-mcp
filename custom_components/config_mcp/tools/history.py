"""MCP Tools for recorded history, logbook and long-term statistics.

All tools here are read-only. They read the recorder database through the
recorder's own query functions, run on the recorder's executor (the database
must never be queried from the event loop).

What the recorder keeps, which matters for every answer here:

- State history (ha_get_history) and logbook entries (ha_get_logbook) are
  kept for the recorder's purge_keep_days (10 days by default).
- Long-term statistics (ha_get_statistics, ha_get_statistic_summary) are kept
  for ever, but only as 5-minute and hourly rows, and only for entities that
  report a state_class (measurement, total, total_increasing). The 5-minute
  rows are purged with the state history; the hourly rows are not.

ha_get_recorder_info reports both horizons, so an agent can tell "no data"
from "older than what is kept".
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant, State
from homeassistant.util import dt as dt_util

from ..const import CONF_HISTORY_READ
from ..mcp_registry import mcp_tool

_LOGGER = logging.getLogger(__name__)

MAX_ENTITIES = 50
DEFAULT_HISTORY_HOURS = 24
DEFAULT_MAX_POINTS = 2000
MAX_POINTS = 20000
MAX_STATISTIC_ROWS = 5000
DEFAULT_LOGBOOK_LIMIT = 500
MAX_LOGBOOK_LIMIT = 5000

PERIODS = ["5minute", "hour", "day", "week", "month"]
STAT_TYPES = ["mean", "min", "max", "sum", "state", "change", "last_reset"]
SUMMARY_TYPES = ["mean", "min", "max", "change"]

_TIME_HELP = (
    "ISO 8601 timestamp, e.g. '2025-12-01T00:00:00' or '2025-12-01'. "
    "Without a timezone it is read in Home Assistant's configured timezone."
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_time(value: Any, name: str) -> datetime | None:
    """Parse an ISO timestamp or date; naive values use HA's timezone."""
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(f"'{name}' must be an ISO 8601 string")
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        date = dt_util.parse_date(value)
        if date is None:
            raise ValueError(f"Invalid '{name}': {value!r}. Use ISO 8601, e.g. 2025-12-01T00:00:00")
        parsed = datetime(date.year, date.month, date.day)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.get_default_time_zone())
    return dt_util.as_utc(parsed)


def _time_range(
    arguments: dict[str, Any], default_span: timedelta
) -> tuple[datetime, datetime]:
    """Resolve start/end, defaulting to the span ending now."""
    end = _parse_time(arguments.get("end_time"), "end_time") or dt_util.utcnow()
    start = _parse_time(arguments.get("start_time"), "start_time") or (end - default_span)
    if start >= end:
        raise ValueError("'start_time' must be before 'end_time'")
    return start, end


def _entity_ids(arguments: dict[str, Any], key: str = "entity_ids", required: bool = True) -> list[str]:
    """Normalise an entity_ids argument (list or comma-separated string)."""
    raw = arguments.get(key)
    if raw in (None, "", []):
        if required:
            raise ValueError(f"'{key}' is required")
        return []
    if isinstance(raw, str):
        ids = [part.strip() for part in raw.split(",")]
    elif isinstance(raw, list):
        ids = [str(part).strip() for part in raw]
    else:
        raise ValueError(f"'{key}' must be a list of entity IDs")
    ids = [i.lower() for i in ids if i]
    for entity_id in ids:
        if "." not in entity_id:
            raise ValueError(f"Not an entity or statistic ID: {entity_id!r}")
    if len(ids) > MAX_ENTITIES:
        raise ValueError(f"At most {MAX_ENTITIES} IDs per call")
    return list(dict.fromkeys(ids))


def _iso(ts: float | datetime | None) -> str | None:
    """Timestamp (epoch seconds or datetime) to a local ISO string."""
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        ts = dt_util.utc_from_timestamp(ts)
    return dt_util.as_local(ts).isoformat()


def _recorder(hass: HomeAssistant):
    """The recorder instance, or a clear error if it is not running."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.helpers.recorder import DATA_INSTANCE

    if DATA_INSTANCE not in hass.data:
        raise ValueError("The recorder is not running, so there is no history to read")
    return get_instance(hass)


def _clamp_int(value: Any, default: int, low: int, high: int, name: str) -> int:
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError) as err:
        raise ValueError(f"'{name}' must be an integer") from err
    return max(low, min(high, number))


def _number(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Recorder info
# ---------------------------------------------------------------------------


@mcp_tool(
    name="ha_get_recorder_info",
    description=(
        "Describe what recorded data Home Assistant holds: how many days of state "
        "history and logbook the recorder keeps (purge_keep_days), the oldest state "
        "and oldest long-term statistic in the database, and the database engine. "
        "Call this first when asking about anything older than a few days: state "
        "history is purged after purge_keep_days, while long-term statistics "
        "(hourly mean/min/max or sums) are kept indefinitely."
    ),
    schema={"type": "object", "properties": {}, "required": []},
    permission=CONF_HISTORY_READ,
)
async def get_recorder_info(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Report the recorder's retention and the span of data it holds."""
    instance = _recorder(hass)

    def _query() -> dict[str, Any]:
        from sqlalchemy import func, select

        from homeassistant.components.recorder.db_schema import (
            States,
            Statistics,
            StatisticsMeta,
            StatisticsShortTerm,
        )
        from homeassistant.components.recorder.util import session_scope

        with session_scope(hass=hass, read_only=True) as session:
            oldest_state = session.execute(select(func.min(States.last_updated_ts))).scalar()
            newest_state = session.execute(select(func.max(States.last_updated_ts))).scalar()
            oldest_stat = session.execute(select(func.min(Statistics.start_ts))).scalar()
            newest_stat = session.execute(select(func.max(Statistics.start_ts))).scalar()
            oldest_short = session.execute(select(func.min(StatisticsShortTerm.start_ts))).scalar()
            stat_count = session.execute(select(func.count(StatisticsMeta.id))).scalar()
        return {
            "oldest_state": _iso(oldest_state),
            "newest_state": _iso(newest_state),
            "oldest_hourly_statistic": _iso(oldest_stat),
            "newest_hourly_statistic": _iso(newest_stat),
            "oldest_5minute_statistic": _iso(oldest_short),
            "statistic_ids": stat_count,
        }

    spans = await instance.async_add_executor_job(_query)
    return {
        "purge_keep_days": instance.keep_days,
        "auto_purge": getattr(instance, "auto_purge", None),
        "database_engine": str(instance.dialect_name) if instance.dialect_name else None,
        "recording": bool(getattr(instance, "recording", True)),
        **spans,
        "note": (
            "State history and logbook go back to oldest_state. Hourly long-term "
            "statistics go back to oldest_hourly_statistic and are never purged."
        ),
    }


# ---------------------------------------------------------------------------
# State history
# ---------------------------------------------------------------------------


@mcp_tool(
    name="ha_get_history",
    description=(
        "Get the recorded state history of one or more entities over a time range: "
        "every state change with its time. Only covers the recorder's retention "
        "window (see ha_get_recorder_info; 10 days by default). For older data, or "
        "for averages and min/max of sensors over long periods, use "
        "ha_get_statistics instead. Numeric states also get a min/max/mean "
        "summary per entity."
    ),
    schema={
        "type": "object",
        "properties": {
            "entity_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": f"Entity IDs, e.g. ['sensor.living_room_temperature'] (max {MAX_ENTITIES})",
            },
            "start_time": {
                "type": "string",
                "description": f"Start of the range (default: {DEFAULT_HISTORY_HOURS} hours before end_time). {_TIME_HELP}",
            },
            "end_time": {
                "type": "string",
                "description": f"End of the range (default: now). {_TIME_HELP}",
            },
            "include_attributes": {
                "type": "boolean",
                "description": "Include each state's attributes (default: false; makes results much larger)",
                "default": False,
            },
            "significant_changes_only": {
                "type": "boolean",
                "description": (
                    "Only significant changes (default: false). For most domains this "
                    "drops attribute-only changes."
                ),
                "default": False,
            },
            "max_points": {
                "type": "integer",
                "description": (
                    f"Maximum states returned per entity (default: {DEFAULT_MAX_POINTS}, "
                    f"max: {MAX_POINTS}). Longer series are evenly thinned and marked truncated; "
                    "the summary always covers every state."
                ),
                "default": DEFAULT_MAX_POINTS,
                "minimum": 1,
                "maximum": MAX_POINTS,
            },
        },
        "required": ["entity_ids"],
    },
    permission=CONF_HISTORY_READ,
)
async def get_history(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Return state changes for entities between two times."""
    from homeassistant.components.recorder import history

    entity_ids = _entity_ids(arguments)
    start, end = _time_range(arguments, timedelta(hours=DEFAULT_HISTORY_HOURS))
    include_attributes = bool(arguments.get("include_attributes", False))
    significant_only = bool(arguments.get("significant_changes_only", False))
    max_points = _clamp_int(arguments.get("max_points"), DEFAULT_MAX_POINTS, 1, MAX_POINTS, "max_points")

    instance = _recorder(hass)
    result = await instance.async_add_executor_job(
        lambda: history.get_significant_states(
            hass,
            start,
            end,
            entity_ids,
            None,  # filters
            True,  # include_start_time_state
            significant_only,
            False,  # minimal_response: always full State objects
            not include_attributes,  # no_attributes
        )
    )

    entities: dict[str, Any] = {}
    for entity_id in entity_ids:
        states: list[State] = [s for s in result.get(entity_id, []) if isinstance(s, State)]
        points = []
        numbers = []
        for state in states:
            point: dict[str, Any] = {"state": state.state, "last_changed": _iso(state.last_changed)}
            if state.last_updated != state.last_changed:
                point["last_updated"] = _iso(state.last_updated)
            if include_attributes:
                point["attributes"] = dict(state.attributes)
            points.append(point)
            value = _number(state.state)
            if value is not None:
                numbers.append(value)

        truncated = len(points) > max_points
        if truncated:
            step = len(points) / max_points
            kept = [points[int(i * step)] for i in range(max_points - 1)]
            kept.append(points[-1])
            points = kept

        entry: dict[str, Any] = {"count": len(states), "states": points}
        if truncated:
            entry["truncated"] = True
            entry["returned"] = len(points)
        if numbers:
            entry["numeric_summary"] = {
                "min": min(numbers),
                "max": max(numbers),
                "mean_of_states": sum(numbers) / len(numbers),
                "numeric_states": len(numbers),
            }
        if states:
            unit = states[-1].attributes.get("unit_of_measurement") if include_attributes else None
            if unit is None:
                current = hass.states.get(entity_id)
                unit = current.attributes.get("unit_of_measurement") if current else None
            if unit:
                entry["unit"] = unit
        entities[entity_id] = entry

    return {
        "start_time": _iso(start),
        "end_time": _iso(end),
        "purge_keep_days": instance.keep_days,
        "entities": entities,
        "note": (
            "The first state of each entity is the state in force at start_time. "
            "mean_of_states is a plain average of recorded states, not time-weighted; "
            "use ha_get_statistics for time-weighted means."
        ),
    }


# ---------------------------------------------------------------------------
# Logbook
# ---------------------------------------------------------------------------


@mcp_tool(
    name="ha_get_logbook",
    description=(
        "Get logbook entries (state changes described in words, automations "
        "triggered, scripts started, and other logbook events) over a time range, "
        "optionally for specific entities or devices. Covers the recorder's "
        "retention window only (see ha_get_recorder_info)."
    ),
    schema={
        "type": "object",
        "properties": {
            "entity_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Only entries for these entities (optional)",
            },
            "device_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Only entries for these devices (optional)",
            },
            "start_time": {
                "type": "string",
                "description": f"Start of the range (default: 24 hours before end_time). {_TIME_HELP}",
            },
            "end_time": {"type": "string", "description": f"End of the range (default: now). {_TIME_HELP}"},
            "limit": {
                "type": "integer",
                "description": f"Maximum entries, newest kept (default: {DEFAULT_LOGBOOK_LIMIT}, max: {MAX_LOGBOOK_LIMIT})",
                "default": DEFAULT_LOGBOOK_LIMIT,
                "minimum": 1,
                "maximum": MAX_LOGBOOK_LIMIT,
            },
        },
        "required": [],
    },
    permission=CONF_HISTORY_READ,
)
async def get_logbook(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Return logbook entries between two times."""
    if "logbook" not in hass.config.components:
        raise ValueError("The logbook integration is not loaded")
    from homeassistant.components.logbook.helpers import async_determine_event_types
    from homeassistant.components.logbook.processor import EventProcessor

    entity_ids = _entity_ids(arguments, required=False) or None
    device_ids_raw = arguments.get("device_ids") or []
    if isinstance(device_ids_raw, str):
        device_ids_raw = [d.strip() for d in device_ids_raw.split(",")]
    device_ids = [str(d) for d in device_ids_raw if d] or None
    start, end = _time_range(arguments, timedelta(hours=24))
    limit = _clamp_int(arguments.get("limit"), DEFAULT_LOGBOOK_LIMIT, 1, MAX_LOGBOOK_LIMIT, "limit")

    processor = EventProcessor(
        hass,
        async_determine_event_types(hass, entity_ids, device_ids),
        entity_ids,
        device_ids,
        None,  # context_id
        timestamp=True,
        include_entity_name=True,
    )
    instance = _recorder(hass)
    events = await instance.async_add_executor_job(processor.get_events, start, end)

    total = len(events)
    if total > limit:
        events = events[-limit:]
    entries = []
    for event in events:
        entry = {k: v for k, v in event.items() if v is not None}
        if "when" in entry:
            entry["when"] = _iso(entry["when"])
        entries.append(entry)

    return {
        "start_time": _iso(start),
        "end_time": _iso(end),
        "count": total,
        "returned": len(entries),
        "truncated": total > len(entries),
        "entries": entries,
    }


# ---------------------------------------------------------------------------
# Long-term statistics
# ---------------------------------------------------------------------------


@mcp_tool(
    name="ha_list_statistic_ids",
    description=(
        "List the entities (and external sources) that have long-term statistics, "
        "with their unit, whether they record a mean (measurements like temperature) "
        "or a sum (meters like energy), and their source. Only these can be queried "
        "with ha_get_statistics, and only these have data older than the recorder's "
        "retention window."
    ),
    schema={
        "type": "object",
        "properties": {
            "search": {
                "type": "string",
                "description": "Only IDs or names containing this text (case-insensitive), e.g. 'temperature'",
            },
            "statistic_type": {
                "type": "string",
                "enum": ["mean", "sum"],
                "description": "Only statistics that record a mean, or only those that record a sum",
            },
            "unit": {"type": "string", "description": "Only statistics in this unit, e.g. '°F' or 'kWh'"},
        },
        "required": [],
    },
    permission=CONF_HISTORY_READ,
)
async def list_statistic_ids(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """List statistic IDs and their metadata."""
    from homeassistant.components.recorder.statistics import async_list_statistic_ids

    _recorder(hass)
    statistic_type = arguments.get("statistic_type") or None
    if statistic_type not in (None, "mean", "sum"):
        raise ValueError("'statistic_type' must be 'mean' or 'sum'")
    search = (arguments.get("search") or "").lower()
    unit = arguments.get("unit") or None

    rows = await async_list_statistic_ids(hass, None, statistic_type)
    items = []
    for row in rows:
        statistic_id = row.get("statistic_id", "")
        name = row.get("name")
        if not name and (state := hass.states.get(statistic_id)):
            name = state.attributes.get("friendly_name")
        if search and search not in statistic_id.lower() and search not in (name or "").lower():
            continue
        row_unit = row.get("statistics_unit_of_measurement") or row.get("display_unit_of_measurement")
        if unit and row_unit != unit:
            continue
        has_mean = row.get("has_mean")
        if has_mean is None and "mean_type" in row:
            has_mean = bool(row["mean_type"])
        items.append({
            "statistic_id": statistic_id,
            "name": name,
            "unit": row_unit,
            "has_mean": bool(has_mean),
            "has_sum": bool(row.get("has_sum")),
            "source": row.get("source"),
            "unit_class": row.get("unit_class"),
        })
    items.sort(key=lambda x: x["statistic_id"])
    return {"count": len(items), "statistics": items}


@mcp_tool(
    name="ha_get_statistics",
    description=(
        "Get long-term statistics rows for one or more statistic IDs (usually "
        "sensor entity IDs) over a time range, aggregated by 5minute, hour, day, "
        "week or month. Measurements (e.g. temperature, humidity) have mean/min/max "
        "per period; meters (e.g. energy, gas, water) have sum/state/change. "
        "Hourly and coarser data are kept indefinitely, so this is the way to read "
        "months or years back. Use ha_list_statistic_ids to find valid IDs."
    ),
    schema={
        "type": "object",
        "properties": {
            "statistic_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": f"Statistic IDs, e.g. ['sensor.outdoor_temperature'] (max {MAX_ENTITIES})",
            },
            "start_time": {"type": "string", "description": f"Start of the range (required). {_TIME_HELP}"},
            "end_time": {"type": "string", "description": f"End of the range (default: now). {_TIME_HELP}"},
            "period": {
                "type": "string",
                "enum": PERIODS,
                "description": (
                    "Aggregation period (default: hour). 5minute rows exist only within "
                    "the recorder's retention window."
                ),
                "default": "hour",
            },
            "types": {
                "type": "array",
                "items": {"type": "string", "enum": STAT_TYPES},
                "description": "Which values to return (default: all of mean, min, max, sum, state, change)",
            },
            "units": {
                "type": "object",
                "description": (
                    "Convert to these units, keyed by unit class, e.g. "
                    "{'temperature': '°C'} or {'energy': 'kWh'} (optional)"
                ),
            },
        },
        "required": ["statistic_ids", "start_time"],
    },
    permission=CONF_HISTORY_READ,
)
async def get_statistics(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Return long-term statistics rows."""
    from homeassistant.components.recorder.statistics import (
        get_metadata,
        statistics_during_period,
    )

    statistic_ids = _entity_ids(arguments, key="statistic_ids")
    start = _parse_time(arguments.get("start_time"), "start_time")
    if start is None:
        raise ValueError("'start_time' is required")
    end = _parse_time(arguments.get("end_time"), "end_time") or dt_util.utcnow()
    if start >= end:
        raise ValueError("'start_time' must be before 'end_time'")
    period = arguments.get("period") or "hour"
    if period not in PERIODS:
        raise ValueError(f"'period' must be one of {PERIODS}")
    types = set(arguments.get("types") or ["mean", "min", "max", "sum", "state", "change"])
    bad = types - set(STAT_TYPES)
    if bad:
        raise ValueError(f"Unknown types {sorted(bad)}; use {STAT_TYPES}")
    units = arguments.get("units") or None
    if units is not None and not isinstance(units, dict):
        raise ValueError("'units' must be an object, e.g. {'temperature': '°C'}")

    instance = _recorder(hass)
    rows = await instance.async_add_executor_job(
        statistics_during_period, hass, start, end, set(statistic_ids), period, units, types
    )
    total_rows = sum(len(series) for series in rows.values())
    if total_rows > MAX_STATISTIC_ROWS:
        raise ValueError(
            f"That is {total_rows} rows (limit {MAX_STATISTIC_ROWS}). Use a coarser "
            "period (day, week, month), a shorter range or fewer statistic IDs, or "
            "ha_get_statistic_summary for a single aggregate."
        )
    metadata = await instance.async_add_executor_job(
        lambda: get_metadata(hass, statistic_ids=set(statistic_ids))
    )

    result: dict[str, Any] = {}
    for statistic_id in statistic_ids:
        meta = metadata.get(statistic_id, (None, {}))[1]
        series = []
        for row in rows.get(statistic_id, []):
            item: dict[str, Any] = {"start": _iso(row.get("start"))}
            for key in ("mean", "min", "max", "sum", "state", "change"):
                if key in types and row.get(key) is not None:
                    item[key] = row[key]
            if "last_reset" in types and row.get("last_reset") is not None:
                item["last_reset"] = _iso(row["last_reset"])
            series.append(item)
        result[statistic_id] = {
            "found": bool(meta),
            "unit": _converted_unit(meta, units),
            "count": len(series),
            "rows": series,
        }

    return {
        "start_time": _iso(start),
        "end_time": _iso(end),
        "period": period,
        "statistics": result,
        "note": "Each row covers the period beginning at 'start' (local time).",
    }


@mcp_tool(
    name="ha_get_statistic_summary",
    description=(
        "Summarise one long-term statistic over a whole time range in a single "
        "answer: time-weighted mean, lowest min and highest max (measurements), "
        "and the change (meters, e.g. energy used). Ideal for questions like "
        "'what was the coldest it got last winter' or 'how much energy did we use "
        "in January'. Uses hourly statistics, so it reaches back indefinitely."
    ),
    schema={
        "type": "object",
        "properties": {
            "statistic_id": {"type": "string", "description": "Statistic ID, e.g. 'sensor.outdoor_temperature'"},
            "start_time": {"type": "string", "description": f"Start of the range (required). {_TIME_HELP}"},
            "end_time": {"type": "string", "description": f"End of the range (default: now). {_TIME_HELP}"},
            "types": {
                "type": "array",
                "items": {"type": "string", "enum": SUMMARY_TYPES},
                "description": "Which values to return (default: mean, min, max, change)",
            },
            "units": {
                "type": "object",
                "description": "Convert to these units, keyed by unit class, e.g. {'temperature': '°C'} (optional)",
            },
        },
        "required": ["statistic_id", "start_time"],
    },
    permission=CONF_HISTORY_READ,
)
async def get_statistic_summary(hass: HomeAssistant, arguments: dict[str, Any]) -> dict[str, Any]:
    """Return aggregate values for one statistic over a period."""
    from homeassistant.components.recorder.statistics import (
        get_metadata,
        statistic_during_period,
    )

    ids = _entity_ids({"statistic_id": [arguments.get("statistic_id")] if arguments.get("statistic_id") else None}, key="statistic_id")
    statistic_id = ids[0]
    start = _parse_time(arguments.get("start_time"), "start_time")
    if start is None:
        raise ValueError("'start_time' is required")
    end = _parse_time(arguments.get("end_time"), "end_time") or dt_util.utcnow()
    if start >= end:
        raise ValueError("'start_time' must be before 'end_time'")
    types = set(arguments.get("types") or SUMMARY_TYPES)
    bad = types - set(SUMMARY_TYPES)
    if bad:
        raise ValueError(f"Unknown types {sorted(bad)}; use {SUMMARY_TYPES}")
    units = arguments.get("units") or None
    if units is not None and not isinstance(units, dict):
        raise ValueError("'units' must be an object, e.g. {'temperature': '°C'}")

    instance = _recorder(hass)
    metadata = await instance.async_add_executor_job(
        lambda: get_metadata(hass, statistic_ids={statistic_id})
    )
    if statistic_id not in metadata:
        raise ValueError(
            f"No long-term statistics for {statistic_id!r}. Use ha_list_statistic_ids "
            "to see which IDs have them."
        )
    values = await instance.async_add_executor_job(
        statistic_during_period, hass, start, end, statistic_id, types, units
    )
    return {
        "statistic_id": statistic_id,
        "start_time": _iso(start),
        "end_time": _iso(end),
        "unit": _converted_unit(metadata[statistic_id][1], units),
        **{k: v for k, v in values.items() if k in types and v is not None},
    }


def _converted_unit(meta: dict[str, Any], units: dict[str, str] | None) -> str | None:
    """The unit values are reported in, after any requested conversion."""
    if not meta:
        return None
    unit = meta.get("unit_of_measurement")
    if units and unit:
        unit_class = meta.get("unit_class")
        if unit_class is None:
            try:
                from homeassistant.components.recorder.statistics import STATISTIC_UNIT_TO_UNIT_CONVERTER

                converter = STATISTIC_UNIT_TO_UNIT_CONVERTER.get(unit)
                unit_class = converter.UNIT_CLASS if converter else None
            except ImportError:
                unit_class = None
        if unit_class and unit_class in units:
            return units[unit_class]
    return unit
