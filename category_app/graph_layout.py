"""Static, deterministic force layout for graph views.

The layout runs in unbounded world coordinates.  The viewport only applies a
camera transform, so the distance between nodes does not depend on how much of
the graph happens to fit on screen.  Edges, repulsion, gravity, and a pinned
center produce the same classes of forces as the graph views in Obsidian, but
without a running simulation: the coordinates settle once and are cached until
the graph data changes.

Nodes that already have coordinates are kept in place when a graph is refreshed.
New nodes are seeded next to an existing neighbour and only locally relaxed,
which makes adding a few files or tags non-disruptive.  A large structural change
falls back to a complete layout.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Iterable, Mapping, Sequence

_GOLDEN_ANGLE = math.pi * (3.0 - math.sqrt(5.0))
_FORCE_GRAVITY = 0.01
_DISCONNECTED_GRAVITY = 1.5
_QUAD_THETA = 0.85
_QUAD_DEPTH = 26
_MIN_BODY_DISTANCE = 24.0


def layout_graph(
    keys: Sequence[str],
    edges: Iterable[tuple[str, str]],
    *,
    span: float,
    center_key: str | None = None,
    previous: Mapping[str, tuple[float, float]] | None = None,
    iterations: int | None = None,
) -> dict[str, tuple[float, float]]:
    """Return settled world coordinates for ``keys``.

    ``span`` is the desired graph extent derived from label sizes; it scales the
    force system rather than fitting the result into a fixed viewport.  If
    ``previous`` contains coordinates for most existing nodes, only new nodes are
    seeded and relaxed while existing nodes remain pinned.  The returned mapping
    always contains exactly the current keys.
    """
    order = list(dict.fromkeys(str(key) for key in keys))
    if not order:
        return {}
    span = max(float(span), 1.0)
    key_set = set(order)
    edge_list = _edge_pairs(edges, key_set)

    previous_points: dict[str, tuple[float, float]] = {}
    if previous:
        for key in order:
            value = previous.get(key)
            if value is None:
                continue
            try:
                x, y = float(value[0]), float(value[1])
            except (TypeError, ValueError, IndexError):
                continue
            if math.isfinite(x) and math.isfinite(y):
                previous_points[key] = (x, y)

    new_keys = [key for key in order if key not in previous_points]
    if previous_points:
        if not new_keys:
            return {key: previous_points[key] for key in order}
        if _can_update_incrementally(len(order), len(previous_points), len(new_keys)):
            positions = {
                key: [previous_points[key][0], previous_points[key][1]]
                for key in order
                if key in previous_points
            }
            anchored = set(previous_points)
            _seed_new_nodes(order, new_keys, positions, edge_list, span)
            _settle(
                order,
                positions,
                edge_list,
                span,
                center_key=None,
                iterations=_incremental_iterations(len(order)),
                pinned=anchored,
                normalize=False,
            )
            return {key: (positions[key][0], positions[key][1]) for key in order}

    return _settle_full(order, edge_list, span, center_key, iterations)


def _can_update_incrementally(total: int, existing: int, new: int) -> bool:
    if total <= 0 or existing <= 0:
        return False
    return existing >= max(1, math.ceil(total * 0.5)) and new <= max(
        8, math.floor(total * 0.35)
    )


def _full_iterations(count: int) -> int:
    if count <= 40:
        return 240
    if count <= 120:
        return 180
    if count <= 400:
        return 120
    if count <= 1000:
        return 80
    return 60


def _incremental_iterations(count: int) -> int:
    if count <= 80:
        return 80
    if count <= 400:
        return 60
    return 40


def _edge_pairs(
    edges: Iterable[tuple[str, str]], key_set: set[str]
) -> list[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for edge in edges:
        try:
            src, dst = str(edge[0]), str(edge[1])
        except (TypeError, IndexError):
            continue
        if src == dst or src not in key_set or dst not in key_set:
            continue
        pairs.add((src, dst) if src < dst else (dst, src))
    return sorted(pairs)


def _settle_full(
    keys: list[str],
    edges: list[tuple[str, str]],
    span: float,
    center_key: str | None,
    iterations: int | None,
) -> dict[str, tuple[float, float]]:
    positions = _seed_positions(keys, span, center_key)
    iteration_count = iterations or _full_iterations(len(keys))
    center = center_key if center_key in positions else None
    _settle(
        keys,
        positions,
        edges,
        span,
        center_key=center,
        iterations=iteration_count,
        pinned={center} if center is not None else set(),
        normalize=True,
    )
    return {key: (positions[key][0], positions[key][1]) for key in keys}


def _seed_positions(
    keys: list[str], span: float, center_key: str | None
) -> dict[str, list[float]]:
    count = len(keys)
    if count == 1:
        return {keys[0]: [0.0, 0.0]}
    radius = 0.32 * span
    positions: dict[str, list[float]] = {}
    for index, key in enumerate(keys):
        ratio = math.sqrt((index + 0.5) / count)
        angle = index * _GOLDEN_ANGLE
        positions[key] = [radius * ratio * math.cos(angle), radius * ratio * math.sin(angle)]
    if center_key in positions:
        positions[center_key] = [0.0, 0.0]
    return positions


def _seed_new_nodes(
    keys: list[str],
    new_keys: list[str],
    positions: dict[str, list[float]],
    edges: list[tuple[str, str]],
    span: float,
) -> None:
    adjacency = _adjacency(keys, edges)
    offset = max(48.0, span / math.sqrt(max(1, len(keys))) * 0.8)
    placed_old = list(positions)
    if placed_old:
        xs = [positions[key][0] for key in placed_old]
        ys = [positions[key][1] for key in placed_old]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        center_x = (min_x + max_x) / 2.0
        center_y = (min_y + max_y) / 2.0
        extent = max(max_x - min_x, max_y - min_y, span * 0.25)
    else:
        center_x = center_y = 0.0
        extent = span
    for new_index, key in enumerate(new_keys):
        angle = (new_index + 1) * _GOLDEN_ANGLE
        neighbors = sorted(neighbor for neighbor in adjacency.get(key, ()) if neighbor in positions)
        if neighbors:
            anchor_x = sum(positions[n][0] for n in neighbors) / len(neighbors)
            anchor_y = sum(positions[n][1] for n in neighbors) / len(neighbors)
            distance = offset * (0.55 + 0.18 * (new_index % 4))
        else:
            anchor_x, anchor_y = center_x, center_y
            distance = max(extent * 0.55, offset)
        positions[key] = [
            anchor_x + math.cos(angle) * distance,
            anchor_y + math.sin(angle) * distance,
        ]


def _adjacency(
    keys: Sequence[str], edges: list[tuple[str, str]]
) -> dict[str, set[str]]:
    adjacency: dict[str, set[str]] = {key: set() for key in keys}
    for src, dst in edges:
        if src in adjacency and dst in adjacency:
            adjacency[src].add(dst)
            adjacency[dst].add(src)
    return adjacency


def _settle(
    keys: list[str],
    positions: dict[str, list[float]],
    edges: list[tuple[str, str]],
    span: float,
    *,
    center_key: str | None,
    iterations: int,
    pinned: set[str],
    normalize: bool,
) -> None:
    if len(keys) < 2:
        return
    count = len(keys)
    index = {key: idx for idx, key in enumerate(keys)}
    xs = [positions[key][0] for key in keys]
    ys = [positions[key][1] for key in keys]
    edge_indexes = [
        (index[src], index[dst])
        for src, dst in edges
        if src in index and dst in index
    ]
    adjacency: dict[int, set[int]] = defaultdict(set)
    for src, dst in edge_indexes:
        adjacency[src].add(dst)
        adjacency[dst].add(src)
    components = _component_count(range(count), adjacency)
    movable = [
        idx for idx, key in enumerate(keys) if key not in pinned
    ]
    if not movable:
        return
    movable_lookup = set(movable)
    if pinned:
        gravity = _FORCE_GRAVITY * 0.5
    else:
        gravity = _DISCONNECTED_GRAVITY if components > 1 else _FORCE_GRAVITY
    k = max(span / math.sqrt(count), _MIN_BODY_DISTANCE)
    k2 = k * k
    temperature = (0.08 if pinned else 0.1) * span
    cooling = max((temperature - 0.5) / max(1, iterations), 0.0)

    for _ in range(iterations):
        dx = [0.0] * count
        dy = [0.0] * count
        if count <= 80:
            _direct_repulsion(xs, ys, k2, dx, dy)
        else:
            _quadtree_repulsion(xs, ys, k2, dx, dy, movable)
        for src, dst in edge_indexes:
            if src not in movable_lookup and dst not in movable_lookup:
                continue
            diff_x = xs[dst] - xs[src]
            diff_y = ys[dst] - ys[src]
            distance = max(math.hypot(diff_x, diff_y), 1e-3)
            force = 2.0 * distance * distance / k
            unit_x, unit_y = diff_x / distance, diff_y / distance
            dx[src] += unit_x * force
            dy[src] += unit_y * force
            dx[dst] -= unit_x * force
            dy[dst] -= unit_y * force
        for idx in movable:
            dx[idx] -= xs[idx] * gravity
            dy[idx] -= ys[idx] * gravity
            length = math.hypot(dx[idx], dy[idx])
            if length < 1e-9:
                continue
            step = min(length, temperature)
            xs[idx] += dx[idx] / length * step
            ys[idx] += dy[idx] / length * step
        if center_key in positions:
            center_idx = index[center_key]
            xs[center_idx] = ys[center_idx] = 0.0
        temperature = max(0.5, temperature - cooling)

    if normalize:
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        extent = max(max_x - min_x, max_y - min_y, 1.0)
        factor = span / extent
        mid_x = (min_x + max_x) / 2.0
        mid_y = (min_y + max_y) / 2.0
        for idx in range(count):
            xs[idx] = (xs[idx] - mid_x) * factor
            ys[idx] = (ys[idx] - mid_y) * factor
        if center_key in index:
            center_idx = index[center_key]
            shift_x, shift_y = xs[center_idx], ys[center_idx]
            for idx in range(count):
                xs[idx] -= shift_x
                ys[idx] -= shift_y
    for key, x, y in zip(keys, xs, ys):
        positions[key] = [x, y]


def _component_count(indices: Iterable[int], adjacency: dict[int, set[int]]) -> int:
    remaining = set(indices)
    count = 0
    while remaining:
        count += 1
        stack = [remaining.pop()]
        while stack:
            current = stack.pop()
            for neighbor in adjacency[current]:
                if neighbor in remaining:
                    remaining.remove(neighbor)
                    stack.append(neighbor)
    return count


def _direct_repulsion(
    xs: list[float],
    ys: list[float],
    k2: float,
    dx: list[float],
    dy: list[float],
) -> None:
    count = len(xs)
    for first in range(count):
        x1, y1 = xs[first], ys[first]
        for second in range(first + 1, count):
            diff_x = x1 - xs[second]
            diff_y = y1 - ys[second]
            distance = max(math.hypot(diff_x, diff_y), 1e-3)
            force = k2 / distance
            unit_x, unit_y = diff_x / distance, diff_y / distance
            dx[first] += unit_x * force
            dy[first] += unit_y * force
            dx[second] -= unit_x * force
            dy[second] -= unit_y * force


class _Quad:
    __slots__ = ("cx", "cy", "half", "mass", "mx", "my", "children", "indices")

    def __init__(
        self,
        cx: float,
        cy: float,
        half: float,
        indices: Iterable[int],
        xs: list[float],
        ys: list[float],
    ) -> None:
        self.cx = cx
        self.cy = cy
        self.half = half
        self.indices = tuple(indices)
        self.children: tuple[_Quad, ...] = ()
        self.mass = float(len(self.indices))
        self.mx = sum(xs[idx] for idx in self.indices) / self.mass
        self.my = sum(ys[idx] for idx in self.indices) / self.mass


def _quadtree_repulsion(
    xs: list[float],
    ys: list[float],
    k2: float,
    dx: list[float],
    dy: list[float],
    movable: list[int],
) -> None:
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    center_x = (min_x + max_x) / 2.0
    center_y = (min_y + max_y) / 2.0
    half = max(max_x - min_x, max_y - min_y, 1.0) * 0.55
    root = _build_quad(list(range(len(xs))), xs, ys, center_x, center_y, half)
    for idx in movable:
        add_x, add_y = _quad_force(root, idx, xs, ys, k2)
        dx[idx] += add_x
        dy[idx] += add_y


def _build_quad(
    indices: list[int],
    xs: list[float],
    ys: list[float],
    cx: float,
    cy: float,
    half: float,
    depth: int = 0,
) -> _Quad:
    quad = _Quad(cx, cy, half, indices, xs, ys)
    if len(indices) <= 1 or depth >= _QUAD_DEPTH or half < 1e-6:
        return quad
    buckets: list[list[int]] = [[], [], [], []]
    for idx in indices:
        quadrant = (1 if xs[idx] >= cx else 0) + (2 if ys[idx] >= cy else 0)
        buckets[quadrant].append(idx)
    if any(len(bucket) == len(indices) for bucket in buckets):
        return quad
    quarter = half / 2.0
    children: list[_Quad] = []
    offsets = (
        (-quarter, -quarter),
        (quarter, -quarter),
        (-quarter, quarter),
        (quarter, quarter),
    )
    for bucket, (offset_x, offset_y) in zip(buckets, offsets):
        if bucket:
            children.append(
                _build_quad(
                    bucket,
                    xs,
                    ys,
                    cx + offset_x,
                    cy + offset_y,
                    quarter,
                    depth + 1,
                )
            )
    quad.children = tuple(children)
    quad.indices = ()
    return quad


def _quad_force(
    quad: _Quad,
    target: int,
    xs: list[float],
    ys: list[float],
    k2: float,
) -> tuple[float, float]:
    diff_x = xs[target] - quad.mx
    diff_y = ys[target] - quad.my
    distance_sq = diff_x * diff_x + diff_y * diff_y
    distance = math.sqrt(distance_sq)
    if quad.children:
        if distance > 1e-9 and quad.half * 2.0 / distance < _QUAD_THETA:
            force = k2 * quad.mass / max(distance, 1e-3)
            return diff_x / distance * force, diff_y / distance * force
        total_x = total_y = 0.0
        for child in quad.children:
            child_x, child_y = _quad_force(child, target, xs, ys, k2)
            total_x += child_x
            total_y += child_y
        return total_x, total_y
    if len(quad.indices) == 1:
        if quad.indices[0] == target:
            return 0.0, 0.0
        distance = max(distance, 1e-3)
        force = k2 / distance
        return diff_x / distance * force, diff_y / distance * force
    total_x = total_y = 0.0
    for idx in quad.indices:
        if idx == target:
            continue
        diff_x = xs[target] - xs[idx]
        diff_y = ys[target] - ys[idx]
        distance = max(math.hypot(diff_x, diff_y), 1e-3)
        force = k2 / distance
        total_x += diff_x / distance * force
        total_y += diff_y / distance * force
    return total_x, total_y
