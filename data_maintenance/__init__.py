#!/usr/bin/env python3
"""Data-maintenance support package (domains D+E: identity, migration, impact).

Import direction (IMPLEMENTATION-CONTRACT §1):
- this package may import ``scripts/acquisition_execution.py`` (canonical,
  read_json, write_json_atomic) and the root ``condition_contract.py``;
- it must never import ``routing/*`` or ``server.py``.
"""
from __future__ import annotations

__all__ = ["dependencies", "identity"]
