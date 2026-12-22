"""The semantic worker boundary is testable without GTK threads."""

from __future__ import annotations

import time
from types import SimpleNamespace

from category_app import search_semantic
from category_app.search_model import SemanticState


class Sink:
    def __init__(self) -> None:
        self.events: list[tuple] = []

    def dispatch(self, callback):
        callback()

    def run(self, work):
        work()

    def search(self, query: str):
        self.events.append(("search", query))
        return [{"tag_id": 1}]

    def backfill(self):
        self.events.append(("backfill",))
        return 2, 3


def test_search_runs_worker_and_delivers_current_generation():
    state = SemanticState()
    sink = Sink()
    runner = search_semantic.SemanticRunner(
        state,
        search=sink.search,
        backfill=sink.backfill,
        dispatch=sink.dispatch,
        run=sink.run,
    )
    got: list[tuple] = []
    seq = runner.start_search("alpha", lambda s, hits, error: got.append((s, hits, error)))
    assert seq == 1
    assert got == [(1, [{"tag_id": 1}], None)]
    assert sink.events == [("search", "alpha")]
    assert not runner.start_search("beta", lambda *_args: None) == seq


def test_search_passes_exception_to_callback():
    state = SemanticState()
    sink = Sink()
    boom = RuntimeError("no model")

    def failing(_query: str):
        raise boom

    runner = search_semantic.SemanticRunner(
        state,
        search=failing,
        backfill=sink.backfill,
        dispatch=sink.dispatch,
        run=sink.run,
    )
    errors: list[Exception | None] = []
    runner.start_search("alpha", lambda _s, _hits, error: errors.append(error))
    assert errors == [boom]


def test_invalidate_makes_old_search_stale():
    state = SemanticState()
    sink = Sink()
    runner = search_semantic.SemanticRunner(
        state,
        search=sink.search,
        backfill=sink.backfill,
        dispatch=sink.dispatch,
        run=sink.run,
    )
    seq = runner.start_search("alpha", lambda *_args: None)
    runner.invalidate()
    assert not state.is_current(seq)


def test_backfill_respects_running_and_backoff():
    state = SemanticState()
    sink = Sink()
    runner = search_semantic.SemanticRunner(
        state,
        search=sink.search,
        backfill=sink.backfill,
        dispatch=sink.dispatch,
        run=sink.run,
    )
    done: list[tuple] = []

    def on_done(*args) -> None:
        done.append(args)
        state.finish_backfill(None, 0.0)

    assert runner.start_backfill(on_done) is True
    assert done == [(2, 3, None)]
    assert state.backfill_running is False
    state.backoff_until = time.monotonic() + 300.0
    assert runner.start_backfill(lambda *args: None) is False
    assert sink.events.count(("backfill",)) == 1


def test_backfill_index_reads_then_updates(monkeypatch):
    calls: list[tuple] = []

    class Conn:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    config = SimpleNamespace()
    monkeypatch.setattr(search_semantic.db, "connect", lambda: Conn())
    monkeypatch.setattr(search_semantic.service, "list_tags", lambda _conn: [{"tag_id": 1}])
    monkeypatch.setattr(search_semantic.service, "list_files", lambda _conn: [{"file_id": 2}, {"file_id": 3}])
    monkeypatch.setattr(
        search_semantic.semantic,
        "prepare_index",
        lambda cfg: calls.append(("prepare", cfg)) or False,
    )
    monkeypatch.setattr(
        search_semantic.semantic,
        "upsert_tags",
        lambda cfg, tags: calls.append(("tags", cfg, len(tags))),
    )
    monkeypatch.setattr(
        search_semantic.semantic,
        "upsert_files",
        lambda cfg, files: calls.append(("files", cfg, len(files))),
    )
    monkeypatch.setattr(
        search_semantic.semantic,
        "prune",
        lambda cfg, tags, files: calls.append(("prune", cfg, len(tags), len(files))) or 0,
    )

    assert search_semantic.backfill_index(config) == (1, 2)
    assert calls == [
        ("prepare", config),
        ("tags", config, 1),
        ("files", config, 2),
        ("prune", config, 1, 2),
    ]
