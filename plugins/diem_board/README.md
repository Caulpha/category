# Diem

将日记从 per 插件中独立出来的 Category 插件。中栏直接显示当天的每日日记，由内置的 multae 编辑器接管；右侧内嵌月历和以前的日记列表。

## 安装

```bash
.venv/bin/pip install -e plugins/diem_board
```

重启 Category 后，从左栏插件页或 `Ctrl+K` →「打开插件页面：Diem」进入。插件页面标题为 **Diem**。

## 编辑范围

- 打开页面时显示今天的日记，并创建当天文件（空文档也是有效 multae 文件）。
- 可编辑视图默认收起大纲，让编辑区和预览并排；工具栏的「目录」按钮可以重新显示大纲。
- 只有**今天**和**昨天**可以编辑；更早的日记以及日历中其他有内容的日期均为只读渲染视图。
- 点击月历里的日期：今天、昨天可编辑；其他有勾的日期进入只读浏览。
- 点击下方条目浏览旧日记；如果条目是昨天，则进入可编辑视图。
- 切换日期前若当前编辑器还有未保存内容，会先尝试保存；保存尚未结束时留在当前页，避免丢失输入。

## 日历与历史

- 月历在页面内右侧顶部，周一开头。有日记内容（文本去空白后非空，或含媒体内容）的日期右下角打勾。
- 日历下方的条目按从新到旧列出昨天及更早的非空日记，跳过昨天之前的空文件。
- 日历下的「今天」按钮和页内日期格都可回到今天。
- 页面使用 multae 原生渲染；只读视图隐藏编辑工具栏、大纲和编辑区。

## 数据

日记保存在 Diem 自己的插件目录，默认路径：

```text
${XDG_DATA_HOME:-~/.local/share}/category/plugins/diem/
  YYYY-MM-DD.multae
  .per-diary-imported
```

可用 `CATEGORY_DIEM_HOME=/path/to/home` 覆盖。每个日期对应一个 multae 文件。

首次打开页面时，如果检测到旧 per 插件留下的 `diary/*.md`（`CATEGORY_PER_HOME/diary`、默认 per 插件数据目录，或迁移前独立 per 的 `~/.local/share/per/diary`、`PER_HOME/diary` 以及 `CATEGORY_PER_IMPORT` 对应的旧数据目录），会把这些文件一次性转换为 `.multae` 复制到 Diem 目录；旧文件保留不动，已存在的目标文件不会被覆盖。只有全部导入成功后才会写入 `.per-diary-imported`，之后不再重复导入；失败的文件会在下次打开页面时重试。

## 测试

```bash
.venv/bin/pytest -q tests/test_diem_plugin.py
```
