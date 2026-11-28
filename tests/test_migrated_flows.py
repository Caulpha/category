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


def test_targeted_ui_modules_do_not_open_write_transactions() -> None:
    for name in ("file_actions.py", "directory_actions.py"):
        source = (PACKAGE / name).read_text(encoding="utf-8")
        assert "writes.transaction" not in source, name
