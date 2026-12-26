#!/usr/bin/env python3
"""Identify a physical object by its occurrence, layer and world state across independent source
relations.
用出现位置、图层和世界状态识别实物，使不同来源的记录能指向同一实例。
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
    # Exclude provenance such as relation, drop table and array position from the physical
    # identity.
    # 关系编号、掉落表和数组下标只标识资料来源，不参与实物身份匹配。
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
