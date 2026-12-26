#!/usr/bin/env python3
"""Stable physical-instance identity for player read-model projections.

Acquisition relation IDs and source row numbers are provenance.  They are not
part of the identity of the world object reached by two independently parsed
relations.  World-stage/layer fields remain identity inputs when present so
that same-coordinate objects in different states are not merged.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any


def normalize_map_id(value: Any) -> str:
    text = str(value or "").replace("\\", "/").rsplit("/", 1)[-1].casefold()
    for suffix in (".msb.dcx", ".msb", "_msb_dcx"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
            break
    return text


def normalize_position(value: Any) -> dict[str, float] | None:
    if isinstance(value, dict):
        try:
            return {axis: round(float(value[axis]), 6) for axis in ("x", "y", "z")}
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(value, (list, tuple)) and len(value) >= 3:
        try:
            return {
                "x": round(float(value[0]), 6),
                "y": round(float(value[1]), 6),
                "z": round(float(value[2]), 6),
            }
        except (TypeError, ValueError):
            return None
    return None


def physical_instance_identity(endpoint: dict[str, Any]) -> dict[str, Any]:
    position = normalize_position(endpoint.get("position"))
    identity: dict[str, Any] = {
        "kind": endpoint.get("kind"),
        "map": normalize_map_id(endpoint.get("map")),
        "position": position,
    }
    # These identify the native occurrence/layer when the source supplies
    # them.  Deliberately excluded: relation id, lot row, source position
    # index, article/source id, and array index.
    for key in (
        "part", "instanceId", "entityId", "npcParamId", "talkId",
        "mapStudioLayer", "worldStage", "worldState", "phase",
        "activationState",
    ):
        if endpoint.get(key) is not None:
            identity[key] = endpoint[key]
    return identity


def physical_instance_key(endpoint: dict[str, Any]) -> str:
    payload = json.dumps(
        physical_instance_identity(endpoint),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return payload


def physical_instance_id(endpoint: dict[str, Any]) -> str:
    digest = hashlib.sha256(physical_instance_key(endpoint).encode("utf-8")).hexdigest()
    return f"physical-instance:{digest[:24]}"
