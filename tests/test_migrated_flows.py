"""UI modules must call high-level operations for these write flows."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "category_app"

# These actions are only allowed from operations.py.  The UI may still read
# through service/db and may use other actions for unrelated flows.
OPERATION_ONLY = {
    "create_file_record",
    "register_tree",
    "unregister_file",
    "rename_tag",
    "delete_tag",
    "copy_file_relations",
    "move_tree_records",
    "unregister_tree_records",
    "delete_tree_records",
    "virtual_move_node",
    "virtual_copy_node",
    "virtual_delete",
    "virtual_extract",
    "create_tag",
    "create_relation_tag",
    "add_tag_to_file",
    "remove_tag_from_file",
    "ensure_relation",
    "add_file_edge",
    "add_tag_edge",
    "clear_file_relations",
    "clear_tag_relations",
    "rename_file_record",
    "update_tag_info",
}


def _action_calls(path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "actions"
            and func.attr in OPERATION_ONLY
        ):
            found.append((node.lineno, func.attr))
    return found


def test_ui_does_not_call_operation_only_actions() -> None:
    offenders: list[str] = []
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name in {"actions.py", "operations.py"}:
            continue
        for lineno, name in _action_calls(path):
            offenders.append(f"{path.relative_to(PACKAGE.parent)}:{lineno}: {name}")
    assert not offenders, "use operations.* instead:\n" + "\n".join(offenders)


def _write_transaction_calls(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id == "writes"
            and func.attr == "transaction"
        ):
            found.append(node.lineno)
    return found


def test_ui_does_not_open_write_transactions() -> None:
    allowed = {"operations.py", "writes.py", "migrate.py"}
    offenders: list[str] = []
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name in allowed:
            continue
        for lineno in _write_transaction_calls(path):
            offenders.append(f"{path.relative_to(PACKAGE.parent)}:{lineno}")
    assert not offenders, "route writes through operations.py:\n" + "\n".join(offenders)
