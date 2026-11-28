"""Window workspace state.

The main window is assembled from mixins, so its state used to be a handful of
public attributes that every mixin read and wrote directly.  This object keeps
the mutable lists/indices in one place and gives tab lifecycle code a narrow
API; the GTK widgets and page construction stay in the window.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_TABS = 15


@dataclass
class WorkspaceState:
    current_dir: Path
    expanded: set[str] = field(default_factory=set)
    rows: list[Any] = field(default_factory=list)
    tabs: list[dict[str, Any]] = field(default_factory=list)
    current_tab: int = -1
    section_open: dict[str, bool] = field(default_factory=dict)

    # -- tabs ---------------------------------------------------------
    def tab_count(self) -> int:
        return len(self.tabs)

    def can_open_tab(self) -> bool:
        return len(self.tabs) < MAX_TABS

    def current(self) -> dict[str, Any] | None:
        if 0 <= self.current_tab < len(self.tabs):
            return self.tabs[self.current_tab]
        return None

    def tab_at(self, index: int) -> dict[str, Any] | None:
        if 0 <= index < len(self.tabs):
            return self.tabs[index]
        return None

    def add_tab(self, tab: dict[str, Any]) -> None:
        self.tabs.append(tab)
        self.current_tab = len(self.tabs) - 1

    def select_tab(self, index: int) -> bool:
        if not (0 <= index < len(self.tabs)):
            return False
        self.current_tab = index
        return True

    def update_tab(self, index: int, values: dict[str, Any]) -> dict[str, Any] | None:
        tab = self.tab_at(index)
        if tab is None:
            return None
        tab.update(values)
        return tab

    def remove_tab(self, index: int) -> dict[str, Any] | None:
        if not (0 <= index < len(self.tabs)):
            return None
        tab = self.tabs.pop(index)
        if not self.tabs:
            self.current_tab = -1
        else:
            self.current_tab = min(index, len(self.tabs) - 1)
        return tab

    # -- history ------------------------------------------------------
    def push_history(self, tab: dict[str, Any], spec: dict[str, Any]) -> None:
        history = tab.setdefault("history", [])
        hindex = int(tab.get("hindex", -1))
        tab["history"] = history[: hindex + 1] + [spec]
        tab["hindex"] = len(tab["history"]) - 1

    def step_history(self, tab: dict[str, Any], delta: int) -> dict[str, Any] | None:
        history = tab.get("history") or []
        index = int(tab.get("hindex", -1)) + delta
        if not (0 <= index < len(history)):
            return None
        tab["hindex"] = index
        spec = history[index]
        return spec if isinstance(spec, dict) else None
