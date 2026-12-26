#!/usr/bin/env python3
"""Stable endpoint identity + legacy adoption/migration for acquisition data.

Domain D+E support module (requirements §5.3). Pure functions, standard library
only, never writes to disk, never imports ``routing/*``, ``server`` or
``research-*``.

Design invariants implemented here (requirements §5.3, numbered as in the doc):

1. ``endpoint_identity`` is derived *only* from
   ``(source_namespace, map_id, instance_key, stage)``.  Never from a display
   name, an array position, proximity or mutable coordinates.
2. When no reliable native identity exists, a persistent, deterministic
   (therefore non-reusable) id is assigned and ``identityBasis="assigned"`` is
   recorded.  It never pretends to be an exact native match.
3. A physical instance may be shared by many items/relations, so endpoint
   identity and physical-instance identity are two separate functions with two
   different id prefixes (``endpoint-`` vs ``physical-instance-``).
4. Renaming and endpoint-array reordering do not change identity: no identity
   input is ever taken from an index, a label or a binding's human text.
5. Deletion leaves a tombstone; retired ids are never reissued
   (``assert_not_recycled``).
6. The migration table keys on
   ``sourceRevision + relationId + endpointIndex + oldEndpointDigest``;
   compatible reads must verify the revision *and* the digest.
7. Ambiguous migration stays unresolved and never substitutes a neighbouring
   endpoint (``classify_migration`` / ``resolve_legacy_reference``).
8. All legal route bindings of one endpoint are kept
   (``endpoint_bindings`` returns every de-duplicated binding).

Documented implementation decisions (see the hand-off report for the gaps):

* ``source_revision`` is accepted by ``legacy_endpoint_identity`` /
  ``adopt_legacy_endpoints`` / ``build_migration_table`` but is deliberately
  *not* mixed into the id: identity must survive a re-activation / revision
  bump as long as the identity inputs are unchanged.  The revision is recorded
  in every migration-table row and checked on every compatible read.
* A legacy endpoint whose only declared identity is a *shared* physical key
  (``physicalInstanceId`` / ``nodeId``) gets an instance key scoped by
  ``relationId`` (``"<relationId>:<physicalKey>"``) so that two relations
  sharing one physical instance still receive two different ``endpointId``
  values (rule 3) while ``physical_instance_identity`` stays identical for
  both.  A declared key is still a declared key, so the basis is ``"native"``
  (see the ``identityBasis`` rules below for derived keys).
* ``identityBasis`` is ``"native"`` **only** when the record really declares a
  native/instance key (``nativeId`` / ``instanceKey``) or a shared physical key
  (``physicalInstanceId`` / ``nodeId``); every *derived* key is reported as
  ``"assigned"``.  A derived value is never masqueraded as an exact match, even
  when it happens to be unique.
* Because the real registry (``data/v1/entities/acquisition-registry.json``,
  56520 relations / 105849 endpoints) declares *no* ``nativeId``/
  ``instanceKey``/``nodeId``/``bindingIds`` at all, a derived tier projects the
  endpoint's declared **placement identifiers** (``part``, ``instanceId``,
  ``entityId``, ``model``, ``npcParamId``, ``sourceRecordId``,
  ``mapStudioLayer``) plus the source-row discriminators
  (``sourcePositionIndex``, ``sourceIndex``) and the map into the instance key.
  These are fields *carried by the record itself*, so they travel with it under
  an endpoint-array reorder or a delete; they are not the endpoint's array
  position.  Measured on the real registry this yields 0 duplicate ids over
  105849 endpoints (102442 via placement identifiers, 3407 via the assigned
  fingerprint), whereas a bare ``relationId + kind`` fallback would have
  collapsed 32698 of them - e.g. the 30 ``enemy_spawn`` endpoints of
  ``drop-20410056-lot204100100`` would all have shared one id.  Coordinate
  objects (``position``) and display names are deliberately not projected.
  Instance keys are scoped by ``relationId``, so ids are unique *within* a
  relation; the registry also contains 7 relation ids that appear twice
  (``boss-drops-godrick_the_grafted``, ``...starscourge_radahn``,
  ``...morgott_the_omen_king``, ``...rykard_lord_of_blasphemy``,
  ``...malenia_blade_of_miquella``, ``...mohg_lord_of_blood``,
  ``...rennala_queen_of_the_full_moon``) as *different* records, which make 3
  endpoint ids repeat across those pairs.  That is an upstream duplicate-id
  defect, not an identity-collision: the module inherits the relation id it is
  given and does not silently invent a different one.
* The source-row discriminators (``sourcePositionIndex`` / ``sourceIndex``) are
  what make tier (c) collision-free.  Six endpoints in 5 relations
  (``pickup-lot12010020``, ``pickup-lot12020140``, ``pickup-lot12020320``,
  ``pickup-lot1035500150``, ``pickup-lot2047440000``) sit on a ``map + part``
  placement key that is byte-identical to a sibling's, and their records differ
  *only* in ``sourcePositionIndex`` / ``inChest`` / ``sourceEvidence``; without
  those discriminators the pairs would share one instance key.  Note the
  distinction: ``sourcePositionIndex`` is a field carried *by the record* (the
  position of the row in the upstream source table), not the endpoint's index in
  the relation's endpoint array, so projecting it stays reorder-invariant - which
  the self-test verifies against real relations.
* ``adopt_legacy_endpoints`` emits exactly the key set of the spec for both the
  relation and its endpoints; other legacy fields are intentionally not
  carried over.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any as _Any
from typing import Iterable as _Iterable
from typing import Mapping as _Mapping
from typing import Sequence as _Sequence

__all__ = [
    "endpoint_identity",
    "physical_instance_identity",
    "endpoint_digest",
    "legacy_endpoint_identity",
    "adopt_legacy_endpoints",
    "build_migration_table",
    "resolve_legacy_reference",
    "classify_migration",
    "assert_not_recycled",
    "endpoint_bindings",
]

#: Number of hex characters kept from a sha256 digest for the id labels.
_DIGEST_LEN = 24

_ENDPOINT_PREFIX = "endpoint-"
_PHYSICAL_PREFIX = "physical-instance-"

#: Accepted legacy spellings of "the endpoint list of a relation".
_ENDPOINT_LIST_KEYS = ("endpoints", "endpointInstances", "instances", "endpointList")

#: Legacy spellings of a per-endpoint native/instance key, most specific first.
_NATIVE_KEY_FIELDS = ("nativeId", "instanceKey")

#: Legacy spellings of a *shared* physical key, most specific first.
_PHYSICAL_KEY_FIELDS = ("physicalInstanceId", "nodeId", "node", "physicalInstanceRef")

#: Stable, record-carried *placement* identifiers: they name the placed object
#: (MSB part, instance, entity, model, param row).  They travel with the record,
#: so they survive a reorder or a delete; they are not the endpoint's array
#: position.  ``position`` (mutable coordinates), display names and evidence
#: prose are deliberately excluded.
_PLACEMENT_KEY_FIELDS = (
    "part",
    "instanceId",
    "entityId",
    "model",
    "npcParamId",
    "sourceRecordId",
    "mapStudioLayer",
)

#: Source-table row discriminators.  These are *source* indices carried by the
#: record, not the endpoint-array index; measured as necessary to tell apart
#: otherwise byte-identical records (see the module docstring).
_SOURCE_INDEX_FIELDS = ("sourcePositionIndex", "sourceIndex")

#: Keys never projected into an invented instance key: coordinates, display
#: names, prose/evidence, and any pre-existing id (an id is not an instance key).
_FINGERPRINT_EXCLUDED = frozenset(
    {
        "position",
        "coordinate",
        "coordinates",
        "x",
        "y",
        "z",
        "name",
        "names",
        "label",
        "treasureName",
        "sourceEvidence",
        "evidence",
        "reason",
        "verification",
        "topologyBinding",
        "extra",
        "endpointId",
        "id",
        "stage",
    }
)

#: Accepted legacy spellings of the binding list of one endpoint.
_BINDING_LIST_KEYS = ("bindingIds", "bindings", "bindingRefs")

#: Keys used when a caller hands ``retired_ids`` as records instead of strings.
_RETIRED_ID_KEYS = ("endpointId", "id", "retiredEndpointId")

_BASIS_NATIVE = "native"
_BASIS_ASSIGNED = "assigned"

_MIGRATION_ROW_KEYS = (
    "sourceRevision",
    "relationId",
    "endpointIndex",
    "oldEndpointDigest",
    "endpointId",
)


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _text(value: _Any) -> str | None:
    """Return a stripped string for a scalar value, else ``None``."""
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return None


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _labelled_digest(prefix: str, text: str) -> str:
    return prefix + _sha256_hex(text)[:_DIGEST_LEN]


def _mapping(value: _Any) -> _Mapping[str, _Any]:
    return value if isinstance(value, _Mapping) else {}


def _relation_id(relation: _Mapping[str, _Any]) -> str:
    return _text(relation.get("id")) or _text(relation.get("relationId")) or "-"


def _relation_endpoint_records(relation: _Mapping[str, _Any]) -> list[_Any]:
    """Return the relation's endpoint records (legacy or already adopted)."""
    for key in _ENDPOINT_LIST_KEYS:
        value = relation.get(key)
        if isinstance(value, (list, tuple)):
            return list(value)
    return []


def _derive_scope(
    endpoint: _Mapping[str, _Any], relation: _Mapping[str, _Any]
) -> tuple[str, str]:
    """Derive ``(source_namespace, map_id)`` from an endpoint/relation pair."""
    endpoint = _mapping(endpoint)
    relation = _mapping(relation)
    source_namespace = (
        _text(endpoint.get("sourceNamespace"))
        or _text(relation.get("sourceNamespace"))
        or _text(relation.get("source"))
        or _text(endpoint.get("namespace"))
        or _text(relation.get("namespace"))
        or "legacy"
    )
    map_id = (
        _text(endpoint.get("map"))
        or _text(endpoint.get("mapId"))
        or _text(relation.get("map"))
        or _text(relation.get("mapId"))
        or "-"
    )
    return source_namespace, map_id


def _declared_physical_key(endpoint: _Mapping[str, _Any]) -> str | None:
    """A physical instance key *explicitly declared* by the record."""
    for field in _PHYSICAL_KEY_FIELDS:
        value = _text(endpoint.get(field))
        if value:
            return value
    return None


def _derived_physical_key(endpoint: _Mapping[str, _Any]) -> str | None:
    """Physical instance key derived from the record's placed-object fields.

    Used only for the ``physicalInstanceId`` **output** field, never as the
    endpoint's own identity input.  Unlike :func:`_structural_projection` this
    deliberately *excludes* the per-record discriminators (``kind``,
    ``spawnKind``, ``sourceIndex``, ...), so that several endpoints which really
    do sit on one placed object share a physical identity.

    Measured on ``acquisition-registry.json``: 8223 such keys are shared by more
    than one endpoint (one ``m11_10_00_00.msb.dcx|c1000_9005`` object backs 539
    endpoints), which is exactly the §5.3-3 case of one physical instance being
    shared by several items/relations.
    """
    map_id = _text(endpoint.get("map")) or _text(endpoint.get("mapId"))
    for field in ("part", "instanceId", "entityId", "sourceRecordId"):
        value = _text(endpoint.get(field))
        if value:
            return f"{map_id or '-'}|{field}={value}"
    return None


def _physical_output_key(endpoint: _Mapping[str, _Any]) -> str | None:
    """Best available physical instance key for the ``physicalInstanceId`` field."""
    return _declared_physical_key(endpoint) or _derived_physical_key(endpoint)


def _structural_projection(endpoint: _Mapping[str, _Any]) -> str | None:
    """Project the record's own stable placement identifiers onto a key string.

    Returns ``None`` when the record declares none.  The array index, mutable
    coordinates (``position``), display names and evidence prose are never used:
    every field here travels *with* the record, so the projection is invariant
    under reordering and deletion.
    """
    parts: list[str] = []
    for field in _PLACEMENT_KEY_FIELDS + _SOURCE_INDEX_FIELDS:
        value = _text(endpoint.get(field))
        if value is not None:
            parts.append(f"{field}={value}")
    if not parts:
        return None
    return "|".join(parts)


def _assigned_fingerprint(endpoint: _Mapping[str, _Any]) -> str:
    """Fingerprint of the record's own scalar fields, order-independent.

    Used only on the ``"assigned"`` path, where no placement identifier exists
    at all (3407 such endpoints in the real registry, e.g. online-map markers).
    Nested structures (which may embed coordinates), display names, prose and
    any pre-existing id are excluded; the remaining scalars are sorted by key so
    the fingerprint does not depend on JSON key order.
    """
    items: list[str] = []
    for key in sorted(endpoint):
        if key in _FINGERPRINT_EXCLUDED:
            continue
        value = endpoint[key]
        if isinstance(value, (_Mapping, list, tuple, set)):
            continue
        text = _text(value)
        if text is not None:
            items.append(f"{key}={text}")
    return "|".join(items)


def _derive_instance_key(
    endpoint: _Mapping[str, _Any], relation: _Mapping[str, _Any]
) -> tuple[str, str]:
    """Derive ``(instance_key, identity_basis)`` for one legacy endpoint.

    Never uses the array index, a display name or mutable coordinates.
    """
    endpoint = _mapping(endpoint)
    relation_id = _relation_id(_mapping(relation))

    # (a) a real, endpoint-scoped native/instance key declared by the record.
    for field in _NATIVE_KEY_FIELDS:
        value = _text(endpoint.get(field))
        if value:
            return value, _BASIS_NATIVE

    # (b) a declared but *shared* physical key -> scope it by relation so two
    #     relations on the same physical instance get two distinct endpoint ids
    #     while physical_instance_identity stays shared.
    #     (real registry: no such field is present today)
    physical_key = _declared_physical_key(endpoint)
    if physical_key:
        return f"{relation_id}:{physical_key}", _BASIS_NATIVE

    # (c) no native key -> derive one from the record's own placement
    #     identifiers.  Deterministic and reorder-invariant, but *derived*, so
    #     the basis is "assigned": we never claim an exact native match.
    projection = _structural_projection(endpoint)
    if projection is not None:
        map_text = _text(endpoint.get("map")) or "-"
        return f"{relation_id}:map={map_text}|{projection}", _BASIS_ASSIGNED

    # (d) not even a placement identifier -> fingerprint whatever the record
    #     does declare, plus the relation id and kind.  Still "assigned".
    kind = _text(endpoint.get("kind")) or _text(endpoint.get("endpointKind")) or "-"
    fingerprint = _assigned_fingerprint(endpoint)
    marker = fingerprint or ",".join(endpoint_bindings(endpoint)) or "-"
    return f"assigned:{relation_id}:{kind}:{marker}", _BASIS_ASSIGNED


def _migration_matches(
    migration_table: _Any,
    relation_id: str,
    source_revision: str,
    old_endpoint_digest: str,
) -> list[_Mapping[str, _Any]]:
    """Rows matching ``(relationId, sourceRevision, oldEndpointDigest)``."""
    matches: list[_Mapping[str, _Any]] = []
    if not isinstance(migration_table, (list, tuple)):
        return matches
    for row in migration_table:
        if not isinstance(row, _Mapping):
            continue
        if _text(row.get("relationId")) != relation_id:
            continue
        if _text(row.get("sourceRevision")) != source_revision:
            continue
        if _text(row.get("oldEndpointDigest")) != old_endpoint_digest:
            continue
        matches.append(row)
    return matches


def _adopted_endpoint_ids(current_endpoints: _Any) -> set[str]:
    ids: set[str] = set()
    if not isinstance(current_endpoints, (list, tuple)):
        return ids
    for endpoint in current_endpoints:
        if not isinstance(endpoint, _Mapping):
            continue
        endpoint_id = _text(endpoint.get("endpointId")) or _text(endpoint.get("id"))
        if endpoint_id:
            ids.add(endpoint_id)
    return ids


# --------------------------------------------------------------------------- #
# §5.3-1 / §5.3-3: the two identity functions (different prefixes, never merged)
# --------------------------------------------------------------------------- #
def endpoint_identity(
    *,
    source_namespace: str,
    map_id: str,
    instance_key: str,
    stage: str | None = None,
) -> str:
    """Stable identity of one acquisition *endpoint*.

    ``sha256("ns:map:instanceKey:stage")[:24]`` with ``stage or "-"``, prefixed
    with ``endpoint-``.  Only the four declared inputs are used: no display
    name, no array index, no proximity, no mutable coordinate.
    """
    namespace_text = _text(source_namespace) or "-"
    map_text = _text(map_id) or "-"
    instance_text = _text(instance_key) or "-"
    stage_text = _text(stage) or "-"
    raw = f"{namespace_text}:{map_text}:{instance_text}:{stage_text}"
    return _labelled_digest(_ENDPOINT_PREFIX, raw)


def physical_instance_identity(
    *, source_namespace: str, map_id: str, instance_key: str
) -> str:
    """Stable identity of the *physical instance* behind one or more endpoints.

    A different function with a different prefix than :func:`endpoint_identity`
    on purpose (§5.3-3): one physical instance may be shared by several items
    and relations, so the two namespaces must never be merged.
    """
    namespace_text = _text(source_namespace) or "-"
    map_text = _text(map_id) or "-"
    instance_text = _text(instance_key) or "-"
    raw = f"{namespace_text}:{map_text}:{instance_text}"
    return _labelled_digest(_PHYSICAL_PREFIX, raw)


# --------------------------------------------------------------------------- #
# §5.3-6: canonical digest of a whole legacy endpoint record
# --------------------------------------------------------------------------- #
def endpoint_digest(endpoint: dict) -> str:
    """Full sha256 of the canonical JSON form of a legacy endpoint record.

    Canonical form: ``sort_keys=True``, ``separators=(",", ":")``,
    ``ensure_ascii=False``.  Used as ``oldEndpointDigest`` so that a migration
    table row survives array reordering (it is keyed by content, not position).
    """
    if not isinstance(endpoint, _Mapping):
        raise TypeError("endpoint_digest() expects a mapping (legacy endpoint record)")
    canonical = json.dumps(
        dict(endpoint),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return _sha256_hex(canonical)


# --------------------------------------------------------------------------- #
# §5.3-1/2/4/5: legacy adoption
# --------------------------------------------------------------------------- #
def legacy_endpoint_identity(
    endpoint: dict, relation: dict, *, source_revision: str
) -> tuple[str, str]:
    """Derive ``(endpointId, identityBasis)`` for one legacy endpoint record.

    ``identityBasis`` is ``"native"`` only when the record declares a real
    native/instance key (or a shared physical key scoped by the relation); any
    *derived* key is reported as ``"assigned"`` so the value is never
    masqueraded as an exact match.  ``source_revision`` is accepted for call-site
    symmetry but is intentionally not part of the identity (identity must
    survive a revision bump; the revision is recorded/checked in the migration
    table instead).
    """
    record = _mapping(endpoint)
    rel = _mapping(relation)
    source_namespace, map_id = _derive_scope(record, rel)
    instance_key, basis = _derive_instance_key(record, rel)
    stage = _text(record.get("stage"))
    endpoint_id = endpoint_identity(
        source_namespace=source_namespace,
        map_id=map_id,
        instance_key=instance_key,
        stage=stage,
    )
    return endpoint_id, basis


def adopt_legacy_endpoints(
    relation: dict,
    *,
    source_revision: str,
    migration_table: dict | None = None,
) -> dict:
    """Return a NEW relation dict with stable endpoint ids (input untouched).

    ``endpoints[]`` entries carry exactly
    ``endpointId, nodeId, kind, map, bindingIds, physicalInstanceId,
    identityBasis, endpointIndex``.  ``endpointIndex`` is kept for the
    migration table only - it is never an identity input.

    ``bindingIds`` are the endpoint's *own* bindings (deduped + sorted); a
    sibling's bindings are never borrowed, and no legal binding is dropped.

    ``migration_table`` (optional) may be a previously built table/list of
    rows: a unique row matching ``(relationId, sourceRevision,
    oldEndpointDigest)`` *and* the same index supplies the already-issued id,
    which keeps re-adoption byte-identical.  No id is ever reissued from a
    tombstone: ``retiredEndpoints`` is checked with
    :func:`assert_not_recycled`.
    """
    rel = _mapping(relation)
    if not isinstance(relation, _Mapping):
        raise TypeError("adopt_legacy_endpoints() expects a relation mapping")

    relation_id = _relation_id(rel)
    records = _relation_endpoint_records(rel)
    # "pass through relation.get('retiredEndpoints') if present, else []":
    # a list/tuple tombstone list is copied verbatim; anything else (a single
    # id, or records carrying an id field) is normalised to ids.
    raw_retired = rel.get("retiredEndpoints")
    retired = (
        list(raw_retired)
        if isinstance(raw_retired, (list, tuple))
        else _normalize_retired(raw_retired)
    )
    known = (
        list(migration_table.get("rows", []))
        if isinstance(migration_table, _Mapping)
        else migration_table
    )

    endpoints: list[dict] = []
    for index, record in enumerate(records):
        if not isinstance(record, _Mapping):
            raise TypeError(
                f"relation {relation_id!r}: endpoint #{index} is not a mapping"
            )
        digest = endpoint_digest(dict(record))
        endpoint_id, basis = legacy_endpoint_identity(
            dict(record), dict(rel), source_revision=source_revision
        )

        reuse = _migration_matches(known, relation_id, source_revision, digest)
        if len(reuse) == 1:
            row_index = reuse[0].get("endpointIndex")
            if isinstance(row_index, int) and row_index == index:
                table_id = _text(reuse[0].get("endpointId"))
                if table_id:
                    endpoint_id = table_id

        assert_not_recycled(endpoint_id, retired)

        source_namespace, map_id = _derive_scope(record, rel)
        physical_key = _physical_output_key(record)
        physical_id = (
            physical_instance_identity(
                source_namespace=source_namespace,
                map_id=map_id,
                instance_key=physical_key,
            )
            if physical_key
            else None
        )

        endpoints.append(
            {
                "endpointId": endpoint_id,
                "nodeId": _text(record.get("nodeId")) or _text(record.get("node")),
                "kind": _text(record.get("kind")) or _text(record.get("endpointKind")),
                "map": _text(record.get("map"))
                or _text(record.get("mapId"))
                or _text(rel.get("map"))
                or _text(rel.get("mapId")),
                "bindingIds": endpoint_bindings(record),
                "physicalInstanceId": physical_id,
                "identityBasis": basis,
                "endpointIndex": index,
            }
        )

    return {
        "id": _text(rel.get("id")) or _text(rel.get("relationId")),
        "entityId": _text(rel.get("entityId")) or _text(rel.get("entity")),
        "method": _text(rel.get("method")),
        "consumable": rel.get("consumable", False),
        "endpoints": endpoints,
        "retiredEndpoints": retired,
    }


def _normalize_retired(value: _Any) -> list[str]:
    """Normalise ``retiredEndpoints`` to a list of plain id strings."""
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        text = _text(value)
        return [text] if text else []
    if not isinstance(value, (list, tuple, set)):
        return []
    retired: list[str] = []
    for item in value:
        if isinstance(item, _Mapping):
            found = None
            for key in _RETIRED_ID_KEYS:
                found = _text(item.get(key))
                if found:
                    break
            if found:
                retired.append(found)
        else:
            text = _text(item)
            if text:
                retired.append(text)
    return retired


# --------------------------------------------------------------------------- #
# §5.3-6: migration table keyed by (revision, relation, index, digest)
# --------------------------------------------------------------------------- #
def build_migration_table(relation: dict, *, source_revision: str) -> list[dict]:
    """One row per endpoint of ``relation``.

    Row: ``{"sourceRevision", "relationId", "endpointIndex",
    "oldEndpointDigest", "endpointId"}`` where ``oldEndpointDigest`` is the
    digest of the **original legacy record** and ``endpointId`` the stable id
    from :func:`adopt_legacy_endpoints`.  The row key is content-based, so the
    table survives array reordering; lookups must still check all four key
    parts (see :func:`resolve_legacy_reference`).
    """
    rel = _mapping(relation)
    if not isinstance(relation, _Mapping):
        raise TypeError("build_migration_table() expects a relation mapping")

    relation_id = _relation_id(rel)
    records = _relation_endpoint_records(rel)
    adopted = adopt_legacy_endpoints(relation, source_revision=source_revision)

    rows: list[dict] = []
    for endpoint in adopted["endpoints"]:
        index = endpoint["endpointIndex"]
        record = records[index] if 0 <= index < len(records) else None
        rows.append(
            {
                "sourceRevision": source_revision,
                "relationId": relation_id,
                "endpointIndex": index,
                "oldEndpointDigest": (
                    endpoint_digest(dict(record))
                    if isinstance(record, _Mapping)
                    else ""
                ),
                "endpointId": endpoint["endpointId"],
            }
        )
    return rows


# --------------------------------------------------------------------------- #
# §5.3-6/7: compatible reads, never by index alone, never a neighbour
# --------------------------------------------------------------------------- #
def resolve_legacy_reference(
    relation_id: str,
    endpoint_index: int,
    old_endpoint_digest: str,
    *,
    migration_table: list[dict],
    source_revision: str,
) -> str | None:
    """Resolve one legacy reference to a stable ``endpointId`` or ``None``.

    Looks the row up by ``(relationId, sourceRevision, oldEndpointDigest)`` and
    then *requires* ``row["endpointIndex"] == endpoint_index``.  It never looks
    up by index alone: after a reorder the old index points at a sibling, and
    returning that sibling would silently write data onto the wrong endpoint.
    """
    matches = _migration_matches(
        migration_table, relation_id, source_revision, old_endpoint_digest
    )
    if len(matches) != 1:
        return None
    row = matches[0]
    row_index = row.get("endpointIndex")
    if not isinstance(row_index, int) or row_index != endpoint_index:
        return None
    return _text(row.get("endpointId"))


def classify_migration(
    relation_id: str,
    endpoint_index: int,
    old_endpoint_digest: str,
    *,
    migration_table: list[dict],
    source_revision: str,
    current_endpoints: list[dict],
) -> dict:
    """Classify one legacy reference: ``resolved`` / ``ambiguous`` / ``unresolved``.

    * ``resolved``   - exactly one row matches ``(relationId, sourceRevision,
      oldEndpointDigest)``, its ``endpointIndex`` equals the requested index,
      and the resulting ``endpointId`` still exists in ``current_endpoints``.
    * ``ambiguous``  - more than one row matches that digest, or the single
      matching row's index differs from the requested index (a reorder).  The
      ``endpointId`` is then ``None``: an ambiguous migration stays unresolved
      instead of guessing a neighbouring endpoint.
    * ``unresolved`` - no row matches, or the resolved endpoint is gone from
      the current endpoint list (deleted / tombstoned).
    """
    matches = _migration_matches(
        migration_table, relation_id, source_revision, old_endpoint_digest
    )
    if not matches:
        return {
            "status": "unresolved",
            "endpointId": None,
            "reason": (
                "no migration row for relationId=%r sourceRevision=%r "
                "oldEndpointDigest=%r" % (relation_id, source_revision, old_endpoint_digest)
            ),
        }
    if len(matches) > 1:
        return {
            "status": "ambiguous",
            "endpointId": None,
            "reason": (
                "%d migration rows share relationId=%r sourceRevision=%r "
                "oldEndpointDigest=%r; digest is not unique"
                % (len(matches), relation_id, source_revision, old_endpoint_digest)
            ),
        }

    row = matches[0]
    row_index = row.get("endpointIndex")
    if not isinstance(row_index, int) or row_index != endpoint_index:
        return {
            "status": "ambiguous",
            "endpointId": None,
            "reason": (
                "migration row for oldEndpointDigest=%r sits at endpointIndex=%r "
                "but %r was requested (endpoint array was reordered); "
                "refusing to substitute a neighbouring endpoint"
                % (old_endpoint_digest, row_index, endpoint_index)
            ),
        }

    endpoint_id = _text(row.get("endpointId"))
    if not endpoint_id:
        return {
            "status": "unresolved",
            "endpointId": None,
            "reason": "migration row has no endpointId",
        }

    present = _adopted_endpoint_ids(current_endpoints)
    if endpoint_id not in present:
        return {
            "status": "unresolved",
            "endpointId": None,
            "reason": (
                "endpointId %r from the migration row is not present in the "
                "current endpoints of relation %r" % (endpoint_id, relation_id)
            ),
        }

    return {
        "status": "resolved",
        "endpointId": endpoint_id,
        "reason": (
            "unique migration row at endpointIndex=%d(sourceRevision=%r, digest match)"
            % (endpoint_index, source_revision)
        ),
    }


# --------------------------------------------------------------------------- #
# §5.3-5 / §5.3-8
# --------------------------------------------------------------------------- #
def assert_not_recycled(new_id: str, retired_ids: _Iterable[_Any] | None) -> None:
    """Raise ``ValueError`` when ``new_id`` has already been retired.

    A retired endpoint id is a tombstone: it may never be reissued to another
    endpoint, not even after a rename or a reorder.
    """
    if retired_ids is None:
        return
    retired = set(_normalize_retired(retired_ids))
    if isinstance(retired_ids, (str, bytes)):
        text = _text(retired_ids)
        retired = {text} if text else set()
    if new_id in retired:
        raise ValueError(
            f"endpoint id {new_id!r} was retired and may never be reissued"
        )


def endpoint_bindings(endpoint: dict) -> list[str]:
    """All legal route bindings of one endpoint: deduped and sorted.

    Keeps *every* legal binding (never only the first one) and never borrows a
    sibling endpoint's bindings.  Returns ``[]`` when the endpoint declares
    none.
    """
    record = _mapping(endpoint)
    raw: _Sequence[_Any] | None = None
    for key in _BINDING_LIST_KEYS:
        value = record.get(key)
        if isinstance(value, (list, tuple, set)):
            raw = list(value)
            break
    if raw is None:
        return []
    collected: set[str] = set()
    for item in raw:
        if isinstance(item, _Mapping):
            found = None
            for key in ("id", "bindingId", "binding"):
                found = _text(item.get(key))
                if found:
                    break
            if found:
                collected.add(found)
        else:
            text = _text(item)
            if text:
                collected.add(text)
    return sorted(collected)
