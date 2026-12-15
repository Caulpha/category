# per

将完整的 **per** 规划器作为 Category 插件接入，页面由原生 GTK4 控件实现，不再内嵌 Web 界面或启动本地 HTTP 服务。时间坐标、拖拽安排、进度目标、父子计划、日记、阅读计划、导入导出和撤销保持完整；控件不设置显式字号，随 Category 的全局字体设置一起缩放。

## 使用

安装后重启 Category，在左侧插件页（拼图按钮）或 `Ctrl+K` →「打开插件页面：per」打开。

- 周、日、月、年视图按日期安排条目；周视图上的格子支持拖拽和点击落下，条目也可拖回「近期待排」「本周待排」或底部「无期限」。
- 进度目标支持目标数、单位、每周次数与排期，并可调整累计值。
- 日记按天写入独立 Markdown 文件，输入停顿 600ms 自动保存，`Ctrl+S` 立即写盘；切换标签页、关闭页面或窗口时也会刷新待保存内容。
- 阅读页仍以独立的 `readplan` 命令为权威来源，只负责调用状态、开始、提交、强制完成、跳过和排到本周。
- 导出/导入使用原生文件对话框，数据格式与原 per 的 `data.json` 一致。

## 数据

插件拥有自己的数据副本，默认路径：

```text
${XDG_DATA_HOME:-~/.local/share}/category/plugins/per/data.json
${XDG_DATA_HOME:-~/.local/share}/category/plugins/per/diary/
```

可用 `CATEGORY_PER_HOME=/path/to/home` 覆盖（`data.json`、`diary/` 都在此目录下）。

首次打开页面时可以显式迁移一次（原文件只读，不修改）：

1. 如果插件还没有 `data.json`，从 `CATEGORY_PER_IMPORT`（per 目录或 `data.json` 路径）、`PER_HOME` 或 `~/.local/share/per/data.json` 复制数据与 `diary/*.md`。不会扫描或依赖独立的 per 源码项目。
2. 如果旧的 **Simple Todo** 插件数据存在，会把其中的任务合并进 per，保留待办、完成、搁置和已放弃状态。旧任务文件不会被删除。

迁移结果记录在数据目录的 `imports.json` 中，之后不会重复导入。如果现有插件数据损坏，不会被覆盖，页面会显示错误。

## 从 Simple Todo 切换

新插件是旧 Simple Todo 的替代品；旧插件需要卸载，避免两个待办页面同时出现：

```sh
.venv/bin/pip uninstall -y category-simple-todo
.venv/bin/pip install -e plugins/per_board
```

随后重启 Category。旧任务文件保留作备份；确认迁移完成后可以自行删除。

## 可选集成

- 阅读页会寻找 `PER_READPLAN`、`~/src/readplan/readplan.py` 或源码祖先下的 `src/readplan/readplan.py`；找不到时其他功能仍可用，只是阅读页显示错误。
- 阅读计划与状态路径可用 `PER_READPLAN_PLANS`、`PER_READPLAN_STATE` 指定。
- 知识按钮仍打开独立的 potentia 服务端口（默认 `127.0.0.1:8765`）；插件不会启动或依赖那个服务。
- 原生页面使用 Category 的全局字体样式，字号设置改变时无需刷新页面。
