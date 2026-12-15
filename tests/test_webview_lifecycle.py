from __future__ import annotations

from category_app.webview_lifecycle import cleanup_widget_tree, dispose_webview


class FakeView:
    def __init__(self, parent=None) -> None:
        self.parent = parent
        self.unparented = False
        self.ran_dispose = False

    def get_parent(self):
        return self.parent

    def unparent(self) -> None:
        self.unparented = True
        self.parent = None

    def run_dispose(self) -> None:
        self.ran_dispose = True


class FakeWidget:
    def __init__(self, children=None) -> None:
        self.children: list[FakeWidget] = list(children or [])
        self._next: FakeWidget | None = None
        self.cleaned_calls = 0

    def get_first_child(self):
        if not self.children:
            return None
        for index, child in enumerate(self.children):
            child._next = self.children[index + 1] if index + 1 < len(self.children) else None
        return self.children[0]

    def get_next_sibling(self):
        return self._next

    def cleanup_webviews(self) -> None:
        self.cleaned_calls += 1


def test_dispose_webview_unparents_before_disposing_and_is_idempotent():
    view = FakeView(parent=object())
    dispose_webview(view)
    first = (view.unparented, view.ran_dispose)
    dispose_webview(view)
    assert first == (True, True)
    assert getattr(view, "_category_webview_disposed", False)


def test_dispose_webview_keeps_the_shared_primary_view():
    view = FakeView()
    view._category_keep_webview = True
    dispose_webview(view)
    assert not view.unparented
    assert not view.ran_dispose


def test_cleanup_widget_tree_invokes_owner_hooks_top_down():
    child = FakeWidget()
    root = FakeWidget([child])
    cleanup_widget_tree(root)
    assert root.cleaned_calls == 1
    assert child.cleaned_calls == 1
