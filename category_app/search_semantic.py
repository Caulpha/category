"""Background semantic search and index backfill.

The search page owns widgets and rendering; this module owns the worker
boundary.  It never imports GTK: callers inject a dispatcher (``GLib.idle_add``
in the app) and may inject a synchronous runner in tests.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from . import db, semantic, service
from .search_model import SemanticState

Dispatch = Callable[[Callable[[], Any]], Any]
Run = Callable[[Callable[[], None]], Any]


def backfill_index(config) -> tuple[int, int]:
    """Index every current tag/file; return the number of each."""
    semantic.prepare_index(config)
    with db.connect() as conn:
        tags = service.list_tags(conn)
        files = service.list_files(conn)
    semantic.upsert_tags(config, tags)
    semantic.upsert_files(config, files)
    semantic.prune(config, tags, files)
    return len(tags), len(files)


class SemanticRunner:
    def __init__(
        self,
        state: SemanticState,
        *,
        search: Callable[[str], list[dict[str, Any]]],
        backfill: Callable[[], tuple[int, int]],
        dispatch: Dispatch,
        run: Run | None = None,
    ) -> None:
        self.state = state
        self._search = search
        self._backfill = backfill
        self._dispatch = dispatch
        self._run = run or (lambda work: threading.Thread(target=work, daemon=True).start())

    def start_search(
        self,
        query: str,
        on_done: Callable[[int, list[dict[str, Any]], Exception | None], None],
    ) -> int:
        seq = self.state.next_generation()

        def work() -> None:
            hits: list[dict[str, Any]] = []
            error: Exception | None = None
            try:
                hits = self._search(query)
            except Exception as exc:  # noqa: BLE001 - worker boundary
                error = exc
            self._dispatch(lambda: on_done(seq, hits, error))

        self._run(work)
        return seq

    def invalidate(self) -> int:
        return self.state.invalidate()

    def start_backfill(
        self,
        on_done: Callable[[int, int, Exception | None], None],
        *,
        force: bool = False,
    ) -> bool:
        if not self.state.begin_backfill(time.monotonic(), force=force):
            return False

        def work() -> None:
            tags = files = 0
            error: Exception | None = None
            try:
                tags, files = self._backfill()
            except Exception as exc:  # noqa: BLE001 - worker boundary
                error = exc
            self._dispatch(lambda: on_done(tags, files, error))

        self._run(work)
        return True
