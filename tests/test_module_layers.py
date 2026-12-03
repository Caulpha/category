"""Keep the large GUI modules split along their extracted layers."""

from __future__ import annotations

import ast
from pathlib import Path

from category_app.app import App, Window, WindowHost
from category_app.app_detail import DetailSectionsMixin
from category_app.app_host import WindowHost as HostModuleClass
from category_app.app_selftest import AppSelfTestMixin
from category_app.multae_editor import MultaeEditorMixin
from category_app.multae_pool import MultaePoolMixin
from category_app.multae_view import MultaeView
from category_app.vim import INSERT, NORMAL, VISUAL, VimEngine
from category_app.vim_text import VimTextMixin


ROOT = Path(__file__).resolve().parents[1]


def _methods(path: str, class_name: str) -> set[str]:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == class_name)
    return {node.name for node in cls.body if isinstance(node, ast.FunctionDef)}


def test_extracted_mixins_are_in_the_mro() -> None:
    assert issubclass(VimEngine, VimTextMixin)
    assert VimEngine._offset is VimTextMixin._offset
    assert issubclass(MultaeView, MultaePoolMixin)
    assert MultaeView._build_pool_card is MultaePoolMixin._build_pool_card
    assert MultaeView._commit_title is MultaeEditorMixin._commit_title
    assert issubclass(App, AppSelfTestMixin)
    assert App._selftest is AppSelfTestMixin._selftest
    assert issubclass(Window, DetailSectionsMixin)
    assert Window._relation_type_section is DetailSectionsMixin._relation_type_section


def test_constants_remain_public_from_vim() -> None:
    assert (NORMAL, INSERT, VISUAL) == ("NORMAL", "INSERT", "VISUAL")


def test_plugin_host_keeps_its_import_path() -> None:
    assert WindowHost is HostModuleClass


def test_large_modules_no_longer_own_extracted_responsibilities() -> None:
    assert "class WindowHost" not in (ROOT / "category_app/app.py").read_text(encoding="utf-8")
    assert "_selftest" not in _methods("category_app/app.py", "App")
    assert "_relation_type_section" not in _methods("category_app/app.py", "Window")
    assert "_build_pool_card" not in _methods("category_app/multae_view.py", "MultaeView")
    assert "_commit_title" not in _methods("category_app/multae_view.py", "MultaeView")
    assert "_offset" not in _methods("category_app/vim.py", "VimEngine")


def test_split_modules_stay_within_their_layer_budget() -> None:
    limits = {
        "category_app/app.py": 1500,
        "category_app/multae_view.py": 1750,
        "category_app/vim.py": 1150,
    }
    for path, limit in limits.items():
        assert len((ROOT / path).read_text(encoding="utf-8").splitlines()) <= limit, path
