# 设计：数据模型与状态契约

项目从空库开始：数据库结构按本契约创建，代码按此实现；结构变更通过 `migrations/` 版本化迁移执行，不修改已应用的迁移。
本文只定「代码要依赖的契约」，交互细节以 `GUI.md` 为准。

## 1. 数据库结构（新库按此创建）

内容表 6 张，外加两张导入映射表：

| 表 | 关键列 | 说明 |
|---|---|---|
| `file` | `file_id`, `sha256`, `mime`, `root_key`, `rel_path`, `original_name` | `(root_key, rel_path)` 唯一；`sha256` 可空 |
| `tag` | `tag_id`, `tag_name`, `tag_info` | 名字不唯一；按 `tag_id` 引用 |
| `relation` | `tag_id` → `tag`, `transitive`, `reflexive`, `is_symmetric` | 关系本身也是 tag |
| `file_tag` | `(file_id, tag_id)` | 只有挂接，没有关系类型 |
| `tag_rel` | `(src, dst, rel)` | `rel`、`src`、`dst` 都必须是真实 tag |
| `file_rel` | `(src, dst, rel)` | 同上，文件之间 |
| `tag_map` / `file_map` | `(source, ext_id)` → id | 导入幂等用 |

不建目录表：目录是磁盘扫描结果，空目录不保证显示。
不物化对称边：只存一条，查询时展开。
不创建 `opener` 表；opener 只在应用层配置中。迁移记录表 `category.schema_migrations` 不属于内容模型。
不在 `relation` 上建「属于」这类全局唯一标志：这类默认关系若需要，由用户在应用层配置里指定，数据库不强制。
虚根不建表：虚根就是一条 `relation` 行，应用层只记「打开过哪些虚根」。

不变量：

- `tag_rel.rel` / `file_rel.rel` 不允许是 `#NULL`，也不允许自环；
- 文件与标签之间没有关系类型；
- 一个文件至少要有一个标签，否则视为未登记（由 service 维护）；
- `file_tag` 与 `tag_rel` 的删除一律显式，不依赖级联做业务判断。

## 2. 应用层配置

`~/.config/category/config.json`（`CATEGORY_CONFIG` 可覆盖），权限 0600：

```json
{
  "version": 1,
  "semantic": {
    "enabled": false,
    "backend": "local",
    "model": "bge-small-zh-v1.5",
    "top_k": 10
  },
  "openers": [
    { "mime": "application/pdf", "command": "evince %f", "label": "Evince" }
  ],
  "virtual_roots": [2, 5],
  "search_trees": [],
  "ui": { "width": 1200, "height": 800 }
}
```

- `openers` 为空 = 打开时弹系统应用选择器；键可为 MIME、扩展名、`type/*` 或 `*`；匹配到的条目严格按列表顺序尝试，失败自动尝试下一条；`command` 为空表示交给系统默认程序，也支持用 `app_id` 记录 desktop 应用；
- `virtual_roots` 只存 `tag_id`，是「打开过的虚根」这一应用层视图；
- `search_trees` 存搜索树节点（查询、模式、子节点），重启恢复；
- 标签页不持久化，重启后为空白工作区；
- 远程 embedding 的 API key 不进这个文件：优先 keyring，退化到 0600 配置并在设置页提示。

## 3. 受管目录与文件

- 受管根：`<程序目录>/file/`，在实目录栏中显示；
- `file/default/` 存放未指定路径的文件，**目录页不显示**；
- 其他目录通过「添加目录」原地扫描登记，仍以磁盘为真源；
- `root_key` 用绝对路径的规范化形式，`rel_path` 相对该根；
- `service.list_dir()` 接收候选根列表并选出最具体的一个，目录树不自行计算 `root_key`；
- 文件名全局唯一是应用层检查（DB 只保证同根同路径唯一）；重名时拒绝并提示；
- 注册文件 = 写 `file` 行 + 至少一条 `file_tag`；注销 = 删 `file` 行（级联清挂接与文件边）。

## 4. 目录与虚目录

实目录：

- `list_dir(path, roots)` 读磁盘；DB 只用来补 `file_id`、mime、标签；
- 展开只列直接子项；深度靠缩进与图标；
- 不跟随符号链接；不可读目录显示错误行。

虚目录（根 `Tag`）：

- 文件子项：`file_tag(tag_id = Tag)`；
- 子目录：`tag_rel(src = Tag, rel = Tag)` 的 `dst`，以及每个 `(src, dst, rel = Tag)` 分量图的根（多根取 `tag_id` 最小者，纯环不产生子目录）；
- 对称关系按 `tag_id` 小者为源；
- 成环冗余显示，同一 tag 高亮联动，同组最多展开一个；
- 虚目录只读；新增/删除挂接通过文件或标签操作完成。

## 5. 搜索

- 基础搜索：`file` 名（`original_name` / `rel_path` 末段）、`tag.tag_name`、`tag.tag_info`，`lower(...) LIKE '%q%'`，不搜正文；
- 关系搜索：位置 `(file,tag)`、`(file,file,tag)`、`(tag,tag,tag)`，可多选取并；
- 搜索树：节点缓存结果，子节点在父结果上再搜，层与层为「与」、节点内为「或」；
- 语义搜索：LanceDB 的 `items_v2` 表，键为 `file:<id>`、`tag:<id>:name`、`tag:<id>:info`；写入时更新，首次启用后台回填；失败时星号置灰，不影响基础与关系搜索。
- 向量生命周期：记录被注销/删除（文件注销、删除文件、删除目录、删除标签）时同步删除对应向量；只解除挂接或从实目录列表移除时记录仍在，向量保留；回填和启动时清理数据库中不存在的失效向量。

## 6. service 接口（草案）

只读：

```
list_dir(path, roots) -> [DirEntry]
file_page(file_id) -> {file, tags, out_edges, in_edges}
tag_page(tag_id) -> {tag, files, out_edges, in_edges}
virtual_page(tag_id) -> [VirtualEntry]
search_basic(q) -> {files, tags}
search_relations(q, positions) -> [RelationHit]
```

写入：

```
register_file(path, tags) / unregister_file(file_id)
create_tag(name, info) / rename_tag / delete_tag
add_file_tag / remove_file_tag
add_tag_edge / remove_tag_edge
create_file(path) / rename_file / move_file
```

写操作的目标契约是：统一经 `category_app/writes.py` 的 `writes.transaction()` 打开写事务，GUI 不直接开事务、不直接写 SQL；`actions`/service 提供带连接的业务函数和校验。只读查询可以使用短生命周期的 `db.connect()`。新增写路径不得绕过这一层。

高风险、跨表且带业务顺序的写流程统一收在 `category_app/operations.py`：文件登记/注销/移动/转换、目录重定位、标签创建/重命名/删除、关系挂接/清理、虚目录操作。这些入口自己开事务、先做参数校验再写库；GUI 通过 `Window._run_operation()` 调用，只传值并展示结果，不再直接调用 `actions.*` 或打开 `writes.transaction()`。

Window 的可变界面状态集中在 `category_app/workspace.py` 的 `WorkspaceState`：标签页列表、当前标签页、侧栏行、当前目录、展开目录与分区开合。标签页生命周期仍由 `tabs.py` 管理，但不再直接维护裸列表；新增 mixin 应通过 `self.workspace` 的方法读写标签状态，而不是各自持有副本。

侧栏一行的复用与挂载收在 `category_app/sidebar_rows.py` 的 `SidebarRowReconciler`：`begin()` 捕获旧行，构建期间只收集新序列，`reconcile()` 再移除/移动/插入变化行；key 与视觉指纹相同时保留原 `Gtk.ListBoxRow`。`SidebarMixin` 只负责构建行和描述视觉状态，不在 Window 上保存 `_reuse_pool`、`_new_rows` 等隐式渲染状态。

单个 `.multae` 文档的磁盘基线集中在 `category_app/multae_session.py` 的 `MultaeSession`：文件 id、正文格式、已保存正文/媒体签名、已加载 mtime、dirty 与错误文本。`MultaeView` 及其 save/history mixin 必须通过 `mark_saved()` / `refresh_dirty()` 更新它，不得再各自维护 `_saved_text`、`_saved_pool_sig`、`_loaded_mtime_ns` 等副本。

预览的 WebKit 生命周期集中在 `category_app/multae_preview.py` 的 `MultaePreview`：WebView 创建与交换、120ms debounce、stale 状态、字号注入和标题滚动。`MultaeView` 仍负责把正文渲染成 HTML（媒体 token、文件引用、KaTeX 判断），但不再持有 `_preview_pending`、`_preview_ready`、`_preview_timer` 等浏览器状态。

搜索树的文档状态集中在 `category_app/search_model.py` 的 `SearchTree`：节点列表、节点 id 序列、展开集合、当前节点、父子引用、可持久化投影与批量删除。`SearchPageMixin` 只保留 GTK 部件、批量选择交互和语义搜索调度，不再直接维护 `search_nodes`、`_node_seq`、`search_expanded`、`current_search_node`，也不得再调用旧的 `_new_node`/`_walk_nodes`/`_find_parent_list`/`_persistable_nodes`/`_assemble_parent_links`。

搜索树与搜索结果的批量选择状态集中在同一模块的 `BatchSelection`：模式、选中集合、顺序、全选与拖动区间选择。`SearchPageMixin` 保留按钮映射和 GTK 手势，但不再持有 `_tree_batch_mode`、`_tree_batch_selected`、`_tree_batch_order`、`_result_batch_*` 这些裸字段。

语义搜索的 generation、pending、backoff 与 backfill 运行标记集中在 `SemanticState`：`next_generation()` / `is_current()` 防止过期结果覆盖，`begin_refresh()` / `begin_backfill()` 管理去重和 300 秒退避。`SearchPageMixin` 仍负责线程、GLib idle 和星标/Spinner，但不再直接维护 `_semantic_seq`、`_sem_pending`、`_semantic_backoff_until`、`_semantic_last_error`、`_backfill_running`。

语义搜索的后台边界收在 `category_app/search_semantic.py`：`SemanticRunner.start_search()` / `start_backfill()` 负责线程和回调投递，`backfill_index()` 负责读标签/文件并更新向量。`SearchPageMixin` 只负责 Spinner、状态文字和结果渲染，测试可注入同步 runner，不启动真实线程。

搜索结果的合并与批量条目准备收在 `category_app/search_results.py`：`collect_tag_ids()`、`merge_file_entries()`、`merge_tag_entries()`、`batch_items()` 都是纯函数；`SearchPageMixin` 只负责查询标签名、构建 GTK 行和按钮。

结果条目、关系分组和折叠区的 GTK 构造收在 `category_app/search_result_view.py` 的 `ResultFlow`：它只接收条目、回调、批量状态和展开状态，不查询数据库；`SearchPageMixin` 负责准备数据、批量删除动作和打开实体。

批量删除工具栏收在同文件的 `ResultBatchBar`：按钮、动作计数和可见性由 `update()` 统一维护，页面只处理进入/退出、全选和实际删除。搜索结果的数据准备进一步收在 `search_results.prepare()`，页面只查询标签名并分派动作。

整页结果布局收在 `category_app/search_result_page.py` 的 `SearchResultView.render(host, ...)`：它只依赖页面传下来的快照、回调和 `host` 动作，负责批量栏、文件/标签区、关系区和状态行。`SearchPageMixin._render_search_results()` 只剩一行委托。


GUI 大模块按职责分层，新增功能不要重新堆回入口文件：

- `category_app/vim.py` 只保留模式状态机、搜索/命令处理和 visual 交互；`vim_text.py` 的 `VimTextMixin` 负责 buffer 原语、移动和操作符。模式常量在 `vim_constants.py`，`vim.py` 继续 re-export。
- `category_app/multae_view.py` 只保留文档/编辑器/预览编排；`multae_pool.py` 的 `MultaePoolMixin` 负责资源池、media/category token 和池卡片。保存、历史、代理仍分别由 `multae_save.py`、`multae_history.py`、`multae_proxy.py` 承担。
- `category_app/app.py` 只保留 `Window` 与 `App` 的启动/窗口编排；内容页构造、重命名与引用扫描在 `app_content.py` 的 `ContentActionsMixin`，命令/快捷键/字体在 `app_commands.py` 的 `CommandsMixin`，插件页面在 `app_plugins.py` 的 `PluginPagesMixin`，右栏详情构造在 `app_detail.py` 的 `DetailSectionsMixin`，插件窄适配器在 `app_host.py`，`--selftest` 编排在 `app_selftest.py` 的 `AppSelfTestMixin`。插件 API 不得直接依赖 GTK Window。
- `tests/test_module_layers.py` 固定这些继承边界和文件行数预算；改动分层时同步更新该测试，而不是把职责重新塞回巨型类。

## 7. 页面与状态（清单）

| 页面 | 状态 |
|---|---|
| 目录页 | 空（无登记目录）、加载、正常、单目录错误 |
| 搜索页 | 空查询、加载、有结果、无结果、语义关闭 |
| 文件页 | 正常、文件缺失、非文本（交给 opener） |
| 标签页 | 正常、空（无文件无入边）、错误 |
| 设置页 | 正常、保存失败、配置损坏 |
| 账户页 | 占位 |
| 虚目录页 | 正常、空、纯环、引用不存在 |

确认框：注销、删除、重命名重名、删除虚子目录、移动目录。


## 文件历史

文件历史使用应用私有快照，不使用 git。每次成功保存前，把即将被覆盖的旧内容写入内容寻址快照；内容与最新一份相同时不重复记录。保留规则为“在最近 N 个版本内且年龄不超过 D 天”，但始终保留最新一份。快照目录权限 0700、文件权限 0600，清理时回收无引用 blob；未保存草稿单独存放，正常保存或关闭后删除。

## 异常边界

面向用户的操作允许在 UI 边界捕获 `Exception`，但静默 `pass` 不允许。UI、后台线程和插件调用的宽捕获必须：

- 向用户展示可行动的错误，或
- 调用 `category_app.diagnostics.report_exception(context, exc)` 留下带 traceback 的日志，或
- 清理资源后重新抛出。

`except Exception: pass` 只适用于明确的探测/关闭路径，并且必须改为显式窄异常；新增静默宽捕获会被 `tests/test_diagnostics.py` 拦截。日志写到 `$XDG_STATE_HOME/category/category.log`（1 MB，保留 3 份），可用 `CATEGORY_LOG_PATH` 覆盖。

## 平台边界（Windows Tkinter 第一阶段）

`category_app` 的 core（`db`、`service`、`actions`、`operations`、`history`、`backup`、`migrate`、`paths`）不得导入 GTK、WebKit 或 Tkinter；GTK UI 在 Linux 入口 `category_app.app`，Windows 入口在独立的 `category_tk` 包。两者共享同一套数据库 schema、迁移文件、受管目录和备份格式。

路径按平台解析：源码树继续使用仓库根下的 `file/`；安装版在 Linux 使用 XDG data/config/cache/state，在 Windows 使用 `%LOCALAPPDATA%\\category`（受管文件、历史、缓存、日志、内置 PostgreSQL 数据）和 `%APPDATA%\\category`（配置）。历史、模型和向量始终放在平台数据目录，不随源码树移动。数据库 DSN 优先级为 `CATEGORY_DSN` → `config.json` 的 `database.dsn` → 开发默认值；`pg_dump`/`pg_restore` 通过 PATH、`CATEGORY_PG_*`、内置 `pgsql/bin` 或 Windows PostgreSQL 安装目录发现。

Windows one-folder 包在 `pgsql/bin`、`pgsql/lib`、`pgsql/share` 携带 PostgreSQL 运行时。`category_app.embedded_db.EmbeddedPostgres` 负责初始化（`initdb`，随机密码、`--locale C`）、启动（`pg_ctl`，仅 loopback + 随机空闲端口）、创建 `category` 数据库和状态查询；连接信息写在数据目录旁的 0600 JSON 文件，密码不进命令行。首次启动的 Tk 向导把选择写入 `config.json` 的 `database.mode`/`database.dsn`，之后直接启动内置集群；失败时回退到外部 DSN 或离线模式。内置服务跨窗口保留，`--stop-embedded` 显式停止。备份/恢复仍走普通 `pg_dump`/`pg_restore`，因此恢复时的客户端主版本必须匹配服务端。

Tk 前端首次启动提供内置/外部数据库向导；主界面提供文件树、UTF-8 文本编辑（撤销/重做、查找/替换、自动换行）和原子保存、导入外部文件、文件重命名（磁盘与数据库同步）、删除到系统回收站、标签查看/增删与全局标签管理（新建普通/关系标签、重命名、删除）、文件/标签/正文搜索、文件关系/反向链接、轻量 Markdown 预览、可切换 1–3 跳的文件关系图、数据库备份/恢复、设置中增删实目录（只读挂载），以及 `.multae` 的只读 Markdown 预览（含媒体缩略图/打开）。Windows/Tk 版明确不实现 `.multae` 的内嵌媒体编辑，也不实现插件页面；这两项只由 GTK 版提供。新增 Windows 功能应优先沉到 `category_app` 的纯服务函数，再分别接两个 UI，不要把业务逻辑写进 `category_tk.app`。

Tk 的标签管理对话框可新建普通标签或关系标签、重命名、删除；删除关系标签会提示并级联删除相关关系边。新建关系标签使用默认的非传递、非自反、非对称标志，标志的细调仍以 GTK 版为准。

Tk 文件关系图默认显示 1 跳，可在窗口顶部切换 1–3 跳；多跳展开由 `service.file_graph_depth()` 复用 `file_graph()` 做 BFS，节点上限 200，避免异常关系网拖垮界面。

Tk 的「文件 → 设置…」可增删实目录。实目录以只读方式挂载到文件树，参与浏览和正文搜索；保存时写回 `config.json` 的 `real_roots`，随后重建 `root_paths()` 并刷新文件树。受管目录本身仍由配置和程序数据位置决定，不在该对话框中修改。
