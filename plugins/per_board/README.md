# per

将完整的 **per** 规划器作为 Category 插件接入。页面内嵌 per 原有的 Web 界面与本地服务，因此时间坐标、拖拽安排、进度目标、父子计划、日记、阅读计划、导入导出和撤销等都保持完整，而不是简化版待办列表。

## 使用

安装后重启 Category，在左侧插件页（拼图按钮）或 `Ctrl+K` →「打开插件页面：per」打开。

- 页面由插件内置的本机 HTTP 服务提供（只绑定 `127.0.0.1` 的随机端口），再用 WebKitGTK 显示。
- 页面刷新（`Ctrl+R`）或重新打开标签页不会重启服务或丢失数据。
- 外部链接和知识按钮会用系统默认浏览器打开，不会把插件页面导航走。
- 页面支持 per 的全部交互；数据更新通过 per 自己的 `/api/data` 保存。

## 数据

插件拥有自己的数据副本，默认路径：

```text
${XDG_DATA_HOME:-~/.local/share}/category/plugins/per/data.json
${XDG_DATA_HOME:-~/.local/share}/category/plugins/per/diary/
```

可用 `CATEGORY_PER_HOME=/path/to/home` 覆盖（`data.json`、`diary/` 都在此目录下）。

首次打开页面时会自动迁移一次（原文件只读，不修改）：

1. 如果插件还没有 `data.json`，从独立 per 项目复制数据与 `diary/*.md`。查找顺序为：
   - `CATEGORY_PER_IMPORT`（per 目录或 `data.json` 路径）；
   - `PER_HOME`；
   - `~/.local/share/per/data.json`；
   - Category 源码树旁的 `per/data.json`（本仓库中为 `../per/data.json`）。
2. 将旧 **Simple Todo** 插件 `tasks.json` 中的任务合并进 per，保留待办、完成、搁置和已放弃状态。旧任务文件不会被删除。

迁移结果记录在数据目录的 `imports.json` 中，之后不会重复导入。如果独立 per 数据损坏，插件不会覆盖它，页面会显示错误。

## 从 Simple Todo 切换

新插件是旧 Simple Todo 的替代品；旧插件需要卸载，避免两个待办页面同时出现：

```sh
.venv/bin/pip uninstall -y category-simple-todo
.venv/bin/pip install -e plugins/per_board
```

随后重启 Category。旧任务文件保留作备份；确认迁移完成后可以自行删除。

## 可选集成

- 阅读页会寻找 `PER_READPLAN`、`~/src/readplan/readplan.py` 或源码祖先下的 `src/readplan/readplan.py`；找不到时其他功能仍可用，只是阅读页不可用。
- per 的知识按钮指向独立 per 服务的常用端口，插件不会强制启动那个服务。

## 说明

这是单用户本地插件：不启用 per 的多账号登录，不访问网络；数据和服务器只在本机。插件关闭应用时停止内置服务。
