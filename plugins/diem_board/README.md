# Diem

将日记从 per 插件中独立出来的 Category 插件。中栏直接显示当天的每日日记，由内置的 multae 编辑器接管；右侧内嵌月历和以前的日记列表。

## 安装

```bash
.venv/bin/pip install -e plugins/diem_board
```

重启 Category 后，从左栏插件页或 `Ctrl+K` →「打开插件页面：Diem」进入。插件页面标题为 **Diem**。

## 编辑范围

- 打开页面时显示今天的日记；当天还没有记录时会创建一条空记录。
- 可编辑视图默认收起大纲，让编辑区和预览并排；工具栏的「目录」按钮可以重新显示大纲。
- 只有**今天**和**昨天**可以编辑；更早的日记以及日历中其他有内容的日期均为只读渲染视图。超过编辑窗口的记录会被自动封存。
- 点击月历里的日期：今天、昨天可编辑；其他有勾的日期进入只读浏览。
- 点击下方条目浏览旧日记；如果条目是昨天，则进入可编辑视图。
- 切换日期前若当前编辑器还有未保存内容，会先尝试保存；保存尚未结束时留在当前页，避免丢失输入。

## 日历与历史

- 月历在页面内右侧顶部，周一开头。有日记内容（文本去空白后非空，或含媒体内容）的日期右下角打勾。
- 日历下方的条目按从新到旧列出昨天及更早的非空日记，跳过昨天之前的空记录。
- 日历下的「今天」按钮和页内日期格都可回到今天。
- 页面使用 multae 原生渲染；只读视图隐藏编辑工具栏、大纲和编辑区。

## 数据

Diem 以私有 SQLite 数据库为唯一事实来源，并在缓存目录为编辑器物化临时的 multae 文件。默认路径：

```text
${XDG_DATA_HOME:-~/.local/share}/category/plugins/diem/
  diem.sqlite3
  cache/
    YYYY-MM-DD.multae
  .per-diary-imported
```

可用 `CATEGORY_DIEM_HOME=/path/to/home` 覆盖。使用自定义目录时，它不在 Category 本地备份的自动扫描范围内，需要自行备份。

- `diem.sqlite3` 保存每篇日记的完整 multae 容器（文本和媒体）、派生纯文本、内容是否为空、封存状态，以及为后续整理准备的 tag/向量表。
- `cache/` 中的 `.multae` 文件只是 `embed_multae` 使用的临时视图，可以删除或重建；保存后内容会同步回数据库。
- 日记的 `open`/`sealed` 状态也保存在数据库中。旧于昨天的记录在没有手动操作时自动转为 `sealed`；封存后的写入会被拒绝。

首次打开页面时，Diem 会把旧版本留在数据目录根下的 `YYYY-MM-DD.multae` 一次性地导入数据库；旧文件保留，损坏的文件会跳过并在启动时提示。如果检测到旧 per 插件留下的 `diary/*.md`（`CATEGORY_PER_HOME/diary`、默认 per 插件数据目录，或迁移前独立 per 的 `~/.local/share/per/diary`、`PER_HOME/diary` 以及 `CATEGORY_PER_IMPORT` 对应的旧数据目录），也会把这些文件一次性转换后导入；旧文件保留不动，已存在的日期不会被覆盖。per 旧日记全部成功转换后才会写入 `.per-diary-imported` 标记；per 文件导入失败时会在下次打开页面重试。

Category 的本地备份会把默认插件数据目录中的 SQLite 数据库（包括 `diem.sqlite3`）纳入 `plugins/`，并在恢复时一并还原；备份不包含已安装的插件代码。设计说明见 [DESIGN.md](DESIGN.md)。

## 测试

```bash
.venv/bin/pytest -q tests/test_diem_plugin.py
```
