# Simple Todo

A small todo page for Category, inspired by the local `per` planner. It keeps
the useful part of `per` — **an action plus a time coordinate** — and leaves out
the drag grid, progress targets, parent plans, diary and reading integration.

## What it does

- Add tasks with one of six time coordinates:
  - 近期（`soon`）：没有日期，按记录先后排序，显示已等待多少天；
  - 某天（`day`）：`YYYY-MM-DD`；
  - 某周（`week`）：ISO 周，如 `2026-W48`；
  - 某月（`month`）：`YYYY-MM`；
  - 某年（`year`）：`YYYY`；
  - 无期限（`none`）。
- Filter by 全部待办 / 近期待排 / 本周 / 本月 / 无期限 / 已完成 / 搁置 / 已放弃.
- Complete, reopen, postpone, drop, restore, edit and delete tasks.
- Undo with the toolbar button or `Ctrl+Z` (50 steps, in memory).
- Tasks are stored in the plugin's own JSON file; Category's database and tags
  are not touched.

Task file:

```text
${XDG_DATA_HOME:-~/.local/share}/category/plugins/simple_todo/tasks.json
```

Override it with `SIMPLE_TODO_DATA=/path/to/tasks.json`.

The JSON format is intentionally small:

```json
{
  "version": 1,
  "items": [
    {
      "id": "…",
      "text": "读 per 的 README",
      "kind": "week",
      "value": "2026-W48",
      "state": "open",
      "created": "2026-11-29T09:00:00+00:00",
      "done_at": ""
    }
  ]
}
```

Writes use a hidden temporary file and `os.replace`, so a crash does not leave a
half-written task file.

## Install

From the Category checkout:

```sh
.venv/bin/pip install -e plugins/simple_todo
```

Restart Category. Open the plugin page from the left sidebar's plugin icon
(the puzzle-piece button), or use `Ctrl+K` →「打开插件页面：Simple Todo」. The
left plugin page lists every installed plugin page with an「打开」button.

To remove it:

```sh
.venv/bin/pip uninstall category-simple-todo
```

## Scope

This is deliberately a **simple** todo page, not a replacement for `per`. It
does not implement drag-and-drop scheduling, progress targets, parent/child
plans, a weekly calendar grid, or per's diary. `per` remains the place for that
full workflow; this plugin is for quickly capturing and closing small tasks
inside Category.
