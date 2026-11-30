"""Offline-only topology evidence contract for B2-B1.

No system calls, network inspection, or runtime permission grants live here.
Unverified facts must never be interpreted as proof of a dedicated interface.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class InterfaceTopology:
    interface: str
    exists: bool
    kind: str
    physical: bool
    master: str | None
    lower_interfaces: tuple[str, ...]
    route_interfaces: tuple[str, ...]
    shared_subnet: bool
    non_charger_peers: bool
