from __future__ import annotations

from copy import deepcopy
from typing import Any


class ConcurrentStateError(RuntimeError):
    """A competing edit cannot be applied without overwriting newer data."""


_MISSING = object()
_KEYED_LISTS = {
    "devices": "id", "interfaces": "id", "links": "id", "alerts": "id",
    "events": "id", "seeds": "key", "seed_credentials": "key",
    "smc_sources": "key", "poll_runs": "id",
}
_INVENTORY_FIELDS = {
    "devices", "links", "seeds", "seed_credentials", "smc_sources",
    "alerts", "interface_history",
}


def merge_snapshot(base: dict[str, Any], desired: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    if int(base.get("inventory_generation", 0)) != int(current.get("inventory_generation", 0)):
        if any(desired.get(field) != base.get(field) for field in _INVENTORY_FIELDS):
            raise ConcurrentStateError("Inventory was cleared while this operation was running; retry with the current state")
    return _merge(base, desired, current, "snapshot")


def _clone(value: Any) -> Any:
    return _MISSING if value is _MISSING else deepcopy(value)


def _merge(base: Any, desired: Any, current: Any, path: str) -> Any:
    if desired == base:
        return _clone(current)
    if current == base or current == desired:
        return _clone(desired)
    if all(isinstance(value, dict) for value in (base, desired, current)):
        result = {}
        for key in dict.fromkeys((*current, *desired, *base)):
            merged = _merge(base.get(key, _MISSING), desired.get(key, _MISSING), current.get(key, _MISSING), f"{path}.{key}")
            if merged is not _MISSING:
                result[key] = merged
        return result
    field = path.rsplit(".", 1)[-1]
    key = _KEYED_LISTS.get(field)
    if key and all(isinstance(value, list) for value in (base, desired, current)):
        if all(isinstance(item, dict) and item.get(key) for value in (base, desired, current) for item in value):
            maps = [{str(item[key]): item for item in value} for value in (base, desired, current)]
            order = dict.fromkeys((*maps[2], *maps[1], *maps[0]))
            result = []
            for identity in order:
                merged = _merge(*(mapping.get(identity, _MISSING) for mapping in maps), f"{path}[{identity}]")
                if merged is not _MISSING:
                    result.append(merged)
            if field in {"events", "poll_runs"}:
                result.sort(key=lambda item: str(item.get("ts") or item.get("created_at") or item.get("started_at") or ""), reverse=True)
            return result
    raise ConcurrentStateError(f"Concurrent edits conflict at {path}; reload and retry")
