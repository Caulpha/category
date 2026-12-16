from __future__ import annotations

import math

from category_app.graph_layout import layout_graph


def _chain(count: int) -> tuple[list[str], list[tuple[str, str]]]:
    keys = [f"n{index}" for index in range(count)]
    edges = [
        (keys[index], keys[(index + 1) % count])
        for index in range(count)
    ]
    return keys, edges


def test_layout_is_deterministic_and_returns_only_current_keys() -> None:
    keys, edges = _chain(12)

    first = layout_graph(keys, edges, span=400.0)
    second = layout_graph(keys, edges, span=400.0)

    assert first == second
    assert set(first) == set(keys)
    assert all(math.isfinite(x) and math.isfinite(y) for x, y in first.values())
    assert len({(round(x, 3), round(y, 3)) for x, y in first.values()}) > 1


def test_incremental_layout_keeps_existing_positions() -> None:
    keys, edges = _chain(5)
    initial = layout_graph(keys, edges, span=300.0)
    saved = {key: initial[key] for key in keys}
    new_key = "n5"

    result = layout_graph(
        [*keys, new_key],
        [*edges, (keys[-1], new_key)],
        span=300.0,
        previous=saved,
    )

    for key in keys:
        assert result[key] == saved[key]
    assert new_key in result
    assert math.isfinite(result[new_key][0])
    assert math.isfinite(result[new_key][1])


def test_unchanged_previous_layout_is_returned_verbatim() -> None:
    keys, edges = _chain(4)
    previous = {key: (float(index * 13), float(index * -7)) for index, key in enumerate(keys)}

    result = layout_graph(keys, edges, span=300.0, previous=previous)

    assert result == previous


def test_removed_nodes_are_omitted_from_incremental_layout() -> None:
    keys, edges = _chain(4)
    previous = {**{key: (float(index), 0.0) for index, key in enumerate(keys)}, "gone": (99.0, 99.0)}

    result = layout_graph(keys, edges, span=300.0, previous=previous)

    assert set(result) == set(keys)
    assert "gone" not in result


def test_large_graph_uses_the_quadtree_and_stays_finite() -> None:
    keys, edges = _chain(85)

    result = layout_graph(keys, edges, span=800.0)

    assert len(result) == 85
    assert all(math.isfinite(x) and math.isfinite(y) for x, y in result.values())
    assert len({(round(x, 1), round(y, 1)) for x, y in result.values()}) > 1


def test_large_change_falls_back_to_a_full_layout() -> None:
    keys, edges = _chain(20)
    partial = {key: (float(index), 0.0) for index, key in enumerate(keys[:5])}

    with_previous = layout_graph(keys, edges, span=600.0, previous=partial)
    fresh = layout_graph(keys, edges, span=600.0)

    assert with_previous == fresh
