"""Geometry helpers for the Tk file-relation graph (UI-free)."""

from __future__ import annotations

import math
from typing import Any, Iterable


def graph_layout(
    nodes: Iterable[dict[str, Any]],
    width: int,
    height: int,
    *,
    radius: int = 220,
) -> dict[str, tuple[float, float]]:
    """Place the center node in the middle and the other nodes in a circle."""
    items = list(nodes)
    if not items:
        return {}
    center = next((node for node in items if node.get("center")), items[0])
    others = [node for node in items if node is not center]
    cx, cy = width / 2.0, height / 2.0
    positions: dict[str, tuple[float, float]] = {str(center["key"]): (cx, cy)}
    if not others:
        return positions
    count = len(others)
    for index, node in enumerate(others):
        angle = -math.pi / 2 + (2 * math.pi * index / count)
        positions[str(node["key"])] = (
            cx + radius * math.cos(angle),
            cy + radius * math.sin(angle),
        )
    return positions


def edge_midpoint(
    start: tuple[float, float], end: tuple[float, float]
) -> tuple[float, float]:
    return ((start[0] + end[0]) / 2.0, (start[1] + end[1]) / 2.0)
