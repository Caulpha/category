"""Pure model for the saved search tree.

The tree stores plain dictionaries because that is the shape persisted in
``config.json``.  This class owns the mutable document state and the
invariants that used to live directly on ``SearchPageMixin``: node ids,
parent links, expansion, the current node, and deletion of subtrees.
"""

from __future__ import annotations

from typing import Any, Iterator


class SearchTree:
    """Mutable search tree backed by the config's ``search_trees`` list."""

    def __init__(
        self,
        nodes: list[dict[str, Any]],
        *,
        sequence: int | None = None,
        expanded: set[str] | None = None,
        current: dict[str, Any] | None = None,
    ) -> None:
        self.nodes = nodes
        self.node_seq = max(self._max_sequence(nodes), sequence or 0)
        self.expanded = expanded if expanded is not None else set()
        self.current = current
        self.assemble()

    @staticmethod
    def _max_sequence(nodes: list[dict[str, Any]]) -> int:
        found: list[int] = []
        stack = list(nodes)
        while stack:
            node = stack.pop()
            raw = str(node.get("id", ""))
            if raw.startswith("n") and raw[1:].isdigit():
                found.append(int(raw[1:]))
            stack.extend(node.get("children", []))
        return max(found, default=0)

    def new_node(self, query: str = "", positions: list[str] | None = None) -> dict[str, Any]:
        self.node_seq += 1
        return {
            "id": f"n{self.node_seq}",
            "query": query,
            "positions": positions or [],
            "children": [],
        }

    def walk(self, nodes: list[dict[str, Any]] | None = None) -> Iterator[dict[str, Any]]:
        for node in self.nodes if nodes is None else nodes:
            yield node
            yield from self.walk(node.get("children", []))

    def find_parent_list(
        self,
        target: dict[str, Any],
        nodes: list[dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]] | None:
        nodes = self.nodes if nodes is None else nodes
        if any(node is target for node in nodes):
            return nodes
        for node in nodes:
            found = self.find_parent_list(target, node.get("children", []))
            if found is not None:
                return found
        return None

    def persistable(self, nodes: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for node in self.nodes if nodes is None else nodes:
            item = {k: v for k, v in node.items() if not k.startswith("_") and k != "parent_node"}
            item["children"] = self.persistable(node.get("children", []))
            out.append(item)
        return out

    def assemble(self) -> None:
        def walk(nodes: list[dict[str, Any]], parent: dict[str, Any] | None) -> None:
            for node in nodes:
                node["parent_node"] = parent
                walk(node.get("children", []), node)

        walk(self.nodes, None)

    def remove_nodes(self, chosen: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
        """Remove the outermost chosen nodes and return (removed, current_cleared)."""
        selected = {id(node) for node in chosen}
        top: list[dict[str, Any]] = []
        for node in chosen:
            parent = node.get("parent_node")
            under_selected = False
            while parent is not None:
                if id(parent) in selected:
                    under_selected = True
                    break
                parent = parent.get("parent_node")
            if not under_selected:
                top.append(node)

        removed: list[dict[str, Any]] = []
        for node in top:
            parent_list = self.find_parent_list(node)
            if parent_list is None:
                continue
            try:
                parent_list.remove(node)
            except ValueError:
                continue
            removed.extend([node, *self.walk(node.get("children", []))])
        if not removed:
            return [], False

        removed_ids = {id(node) for node in removed}
        for node in removed:
            self.expanded.discard(str(node.get("id", "")))
        current_cleared = self.current is not None and id(self.current) in removed_ids
        if current_cleared:
            self.current = None
        self.assemble()
        return removed, current_cleared


class BatchSelection:
    """Selection state shared by the search tree and result batch modes."""

    def __init__(self) -> None:
        self.mode = False
        self.selected: set[Any] = set()
        self.order: list[Any] = []

    def enter(self, order: list[Any] | None = None) -> None:
        self.mode = True
        self.selected.clear()
        if order is not None:
            self.order = list(order)

    def exit(self) -> None:
        self.mode = False
        self.selected.clear()

    def adopt_order(self, order: list[Any]) -> None:
        self.order = list(order)
        available = set(order)
        self.selected.intersection_update(available)

    def toggle(self, key: Any, active: bool) -> None:
        if active:
            self.selected.add(key)
        else:
            self.selected.discard(key)

    def select_all(self) -> set[Any]:
        if not self.order:
            return set()
        if all(key in self.selected for key in self.order):
            return set()
        return set(self.order)

    def range_selection(self, anchor: Any, current: Any, base: set[Any]) -> set[Any]:
        try:
            left = self.order.index(anchor)
            right = self.order.index(current)
        except ValueError:
            return set(base)
        start, end = sorted((left, right))
        selected = set(base)
        selected.update(self.order[start : end + 1])
        return selected


class SemanticState:
    """Generation and retry bookkeeping for semantic search/backfill."""

    def __init__(self) -> None:
        self.generation = 0
        self.pending = False
        self.backfill_running = False
        self.last_error = ""
        self.backoff_until = 0.0

    def next_generation(self) -> int:
        self.generation += 1
        return self.generation

    def invalidate(self) -> int:
        return self.next_generation()

    def is_current(self, generation: int) -> bool:
        return generation == self.generation

    def begin_refresh(self, now: float) -> bool:
        if self.pending or now < self.backoff_until:
            return False
        self.pending = True
        return True

    def finish_refresh(self) -> None:
        self.pending = False

    def begin_backfill(self, now: float, *, force: bool = False) -> bool:
        if self.backfill_running:
            return False
        if not force and now < self.backoff_until:
            return False
        self.backfill_running = True
        return True

    def finish_backfill(self, error: str | None, now: float, *, backoff: float = 300.0) -> None:
        self.backfill_running = False
        if error:
            self.last_error = error
            self.backoff_until = now + backoff
        else:
            self.last_error = ""
            self.backoff_until = 0.0
