# category

单机单用户的知识库：文件、标签、关系，以及由它们派生的目录、虚目录与图目录。

当前是**重建版**：旧实现（expdb / category 第一版）已全部移除；库结构由 versioned migration 创建。
设计与契约先于代码：

- `GUI.md` —— 界面与交互设计，以它为准。
- `DESIGN.md` —— 数据模型、应用层状态、service 接口草案。
- `category_app/` —— 实现（M2 实目录/登记/标签/opener/设置、M3 虚目录、M4 搜索、M5 语义）。
- `PLUGINS.md` —— 公开插件 API（Host 接口、命令注册、entry point、生命周期）。
- `plugins/simple_todo/` —— Simple Todo 示例插件（独立安装，安装后从左栏插件页打开，见其 README）。
- 内置 `Notes` 插件：在 `.multae` 内容页生成只含标题骨架的 `Notes:<文件名>` 笔记；设置页可启用/停用、复制原标签、复制原 file 边、绑定固定标签。

## 技术基线

| 项 | 当前 |
|---|---|
| 语言 | Python 3.12 |
| 界面 | Linux: GTK 4（PyGObject）；Windows: Tkinter（第一阶段） |
| 数据库 | PostgreSQL 16+，库名 `category`，结构由迁移管理；Windows 发行包内置 PostgreSQL 17.5 |
| 应用状态 | `~/.config/category/config.json`，`CATEGORY_CONFIG` 可覆盖 |
| 语义向量 | LanceDB（可选依赖，未安装时自动降级） |

## 安装

PyGObject/GTK/WebKit 由系统包提供（Linux 桌面）；Python 包声明 psycopg、
markdown-it-py 和 Pillow。因此先装系统依赖，再用 `--system-site-packages` 的虚拟环境安装：

```bash
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 \
  gir1.2-webkit-6.0 libgtksourceview-5-0 postgresql-client ffmpeg poppler-utils
python3 -m venv --system-site-packages .venv
.venv/bin/pip install .
.venv/bin/category --doctor
.venv/bin/category
```

`category --doctor` 会检查 Python 3.12、GTK 4、WebKit 6、GtkSource 5、`pg_dump`、
数据库连接和迁移状态；任何必需项失败都会返回非零。`category --version` 输出版本。
不安装也可继续用 `python3 -m category_app.app` 运行源码树。

`pip install .` 会安装 `category` 命令、桌面入口、图标和迁移 SQL。源码树运行时
受管文件仍在仓库根 `file/`（保持旧行为）；安装后使用
`$XDG_DATA_HOME/category/file`（默认 `~/.local/share/category/file`），可用
`CATEGORY_DATA_DIR` 覆盖。桌面入口的 `Exec=category`，不再依赖仓库绝对路径。

开发时可用：

```bash
python3 -m pip install -e '.[dev]'
```

### Windows（Tkinter 第一阶段）

Windows 不要求安装 GTK/WebKit，使用官方 Python 自带的 Tkinter 前端：

```powershell
python -m pip install .
category-tk --doctor
category-tk
```

Windows 发行包内置 PostgreSQL 17，不需要用户单独安装数据库。第一次启动会显示
首启向导，默认「使用内置数据库」：程序在 `%LOCALAPPDATA%\category\pgsql` 初始化
私有集群、创建 `category` 数据库并自动应用迁移；数据只监听 `127.0.0.1` 的随机空闲端口，
连接密码保存在同目录的 0600 连接文件中。也可以选择「连接已有的 PostgreSQL」，
或先以离线模式浏览文件；之后可在「文件 → 设置…」查看配置位置并为知识库添加实目录。

内置服务在关闭窗口后保留运行，方便下次秒开；需要停止时运行
`category-tk --stop-embedded`。外部连接串仍可通过「数据库 → 设置数据库连接…」写入
`%APPDATA%\category\config.json`，或用 `CATEGORY_DSN` 覆盖；`pg_dump`/`pg_restore`
优先使用内置版本，也可用 `CATEGORY_PG_DUMP`/`CATEGORY_PG_RESTORE` 指定。Windows 数据目录为
`%LOCALAPPDATA%\category`（受管文件、历史、日志、内置数据库），配置在
`%APPDATA%\category`。

Tk 前端目前覆盖文件树、文本编辑/原子保存（含撤销/重做、查找/替换、自动换行）、导入外部文件、文件重命名（磁盘与数据库同步）、删除到系统回收站、标签查看/增删与全局标签管理（新建普通/关系标签、重命名、删除）、文件/标签/正文搜索、文件
关系与反向链接、轻量 Markdown 预览（标题/列表/代码/引用）、可切换 1–3 跳的文件关系图、数据库备份/恢复目录选择、设置中增删实目录（只读挂载），以及
`.multae` 的只读 Markdown 预览与媒体缩略图/打开；Tk 版对 `.multae` 的能力到此为止，不提供内嵌媒体编辑（该能力只属于 GTK 版），插件页面也仍只在 GTK 版。Windows 打包
脚本和限制见
[packaging/windows/README.md](packaging/windows/README.md)。Tk 的「数据库」菜单可立即备份、恢复备份或打开默认备份目录；恢复请求会在下次启动时先创建安全备份再执行，失败时保留当前库。如需不安装 Python 的
one-folder 发行版，按该文档运行 `build.ps1` 生成 `dist\category-tk`，整目录复制使用；
装有 Inno Setup 时同一脚本还会生成 `dist\Category-Setup-0.1.0.exe`，按用户安装并带
开始菜单/卸载入口，卸载前会停止内置数据库。
源码树仍可用 `python -m category_app.app` 运行 GTK 版。

## 数据库迁移

启动时会自动应用 `migrations/` 下的迁移；也可以手动运行：

```bash
python3 -m category_app.migrate
python3 -m category_app.migrate --status
```

已应用的版本和校验和记录在 `category.schema_migrations`。修改已应用的迁移会被拒绝，新的结构变更请新增一个 `NNN_name.sql`，不要修改旧文件。`schema.sql` 只是首次安装入口；`schema_reset.sql` 会删除整个 schema，**只用于可丢弃的本地库**。

图目录树在进程内按图根缓存；数据库触发器维护每个关系 tag 的 revision，`file_rel`、文件名/路径和标签名变化时让相关缓存失效，左栏重建时只重新查询发生变化的图根。左栏刷新按行 key/指纹复用未变化的 GTK 行，只对增删或显示变化的行做增量替换。

## 语义搜索（可选）

默认关闭。安装可选依赖后可在「应用设置 → 启用语义搜索」打开；本地模型默认只用已缓存文件，不会在缺模型时反复联网重试，首次下载需在设置里打开「模型缺失时允许联网下载」：

```bash
python3 -m pip install -r requirements-semantic.txt
```

- 本地后端（S1）：`fastembed` + `bge-small-zh-v1.5`，向量写入 `~/.local/share/category/vectors`；模型存放在 `~/.local/share/category/models`（可用 `CATEGORY_MODEL_DIR` 覆盖），不会使用 fastembed 默认的系统临时目录；
- 远程后端（S2）：任何 OpenAI 兼容的 embeddings 接口，在配置文件的 `semantic.api_base` / `api_key` 中设置；
- 依赖缺失、模型加载失败或未启用时，搜索框右侧的星号置灰，基础/关系搜索照常工作；
- 打开开关时会回填现有标签与文件；此后新建/重命名/登记/删除等写入会触发 800ms 防抖的全量增量刷新（数据量大时应改成按 id 增量，见 `DESIGN.md`）。

## 运行

```bash
python3 -m category_app.app
```

数据库连接默认 `postgresql://caulpha:category@127.0.0.1:5432/category`，可用 `CATEGORY_DSN` 覆盖；配置在 `~/.config/category/config.json`（`CATEGORY_CONFIG` 覆盖）。语义搜索需要可选依赖：

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements-semantic.txt
.venv/bin/python -m category_app.app
```

## 内置 Markdown 编辑器

```bash
python3 -m category_app.app --editor path/to/file.md
```

文件页对文本文件也有「编辑」按钮；无后缀或文本文件还提供「转换为 .multae」（删除源文件）和「生成 .multae」（保留源文件）两个按钮：无后缀 `foo` → `foo.multae`，`a.md` → `a.multae`。编辑器左侧源码、右侧 Markdown/KaTeX 预览，工具栏「展开编辑」与「收起预览」同级，可分别收起源码或预览且至少保留一侧，代码块由 Pygments 高亮并可复制；设置页可开启 Vim 模式（第一版按键见 `GUI.md`），并可单独开启「Vim 系统剪贴板」，让 Vim 的 yank/delete 与 `p`/`P` 使用系统剪贴板。右栏详情中的文件标签使用紧凑 chip，标签右键可打开标签或删除挂接；出边、入边标题右侧都有加号，点击可快捷添加 `file → file` 关系，边行右键可打开目标或删除关系；快捷关系对话框的关系标签和目标行都带「新建…」按钮，可直接创建标签或文件并回填，之后仍由「添加关系」提交；目标候选会排除当前实体，关系实例对话框与新建关系页的源/目标候选也互相排除，不能形成自环；tag 详情页的出/入边与两个关系实例区也提供同样的加号和删除菜单，页内文件列表每行右键可打开文件或移除标签挂接。删除或添加这些关系后，当前文件/标签内容页会自动重建，侧栏与右栏同步刷新。右栏 graph view 显示当前文件/标签的一跳关系图，文件节点名称省略扩展名（完整文件名保留在悬停提示中），文件页把 tag 作为连线并支持作为源、作为靶、混合三种视图，标签页支持出边、入边、融合和关系视图，悬停连线可查看关系标签与备注；文件节点是完整名称的小圆球，虚目录 graph view 的目录节点是绿色正方形（箭头停在方形边界外），名称加粗并几何精度渲染；中心文件节点用绿色而非更大尺寸区分。单击节点会按快捷打开设置进入编辑器或内容页；右键菜单可进入内容页，也可高亮出边、入边、相连边，或取消出/入边高亮、清除全部高亮。已高亮的边不会重复高亮，部分重叠时只补未高亮边；取消出/入边只移除对应方向的边并保留其他高亮与颜色。高亮边使用指定颜色和同色箭头，未参与高亮的节点/边淡化；颜色按设置中的自动颜色列表依次使用（默认紫色，列表长度为自动次数 n），超过后弹出颜色选择器。可用滚轮或右上角按钮缩放（25%–800%）、拖动平移。进入 `.multae`/Carpe 后 graph view 仍按登记文件 id 保持。左栏目录页在实目录、虚目录之外还有只读的图目录：每个 `file → file` 关系标签作为图根（图根可从右键菜单隐藏，命令面板可恢复），`file1 → file2` 表示 file1 是 file2 的父目录，根为无入边的文件，环用重复行终止。虚目录根和图目录根的右键都有「graph view」，会新建中区块标签页，不显示根 tag，只展示根下单元之间的结构；这些边固定表示根 tag 的传递关系，不做悬停信息，节点仍可单击/右键打开。设置页按语义搜索、编辑器与历史、关系图、文件快捷打开、打开方式、快捷键分组为可展栏；关系图组可增删/修改高亮自动颜色（颜色选择器）；还可设置新建文件默认格式（无后缀时自动追加，默认 `md`；`multae` 会创建空容器），虚目录的「添加文件…」也遵循该默认格式；以及界面与预览字体大小。应用级快捷键默认 `Ctrl+K` 打开命令面板、`Ctrl+E` 收起/展开编辑页、`Ctrl+Q` 收起/展开预览、`Ctrl+R` 刷新当前页、`Ctrl+A` 收起/展开左栏、`Ctrl+D` 收起/展开右栏，另可用 `Ctrl++` / `Ctrl+-` 调整字体；快捷键可在「快捷键」分组修改。KaTeX 与 GtkSourceView typelib 已随仓库放在 `category_app/vendor/`，无需联网；保存前会把旧内容写入应用私有历史，未保存草稿会自动保存并在重开时提示。

## `.multae` 容器

`.multae` 是单文件、顺序 packet 的文档容器：文本和媒体按文档顺序保存，viewer/editor 按 MIME 调度。v1 不存持久 packet id 或全局表，正文中的媒体位置用单个 4 字节 PUA 标量表示；格式、Python API 与 CLI 见 [MULTAE.md](MULTAE.md)。

```bash
python3 -m multae list book.multae
python3 -m multae verify book.multae
python3 -m category_app.app --multae book.multae
```

文件页对 `.multae` 显示「打开 .multae」，打开内置查看/编辑标签页：整个文档是一段正文，可见的 `{{multae:N}}` token 标记媒体位置；正文编辑区顶部是文档标题输入框，标题就是 `.multae` 文件名（不含扩展名），按 Enter 或离开输入框会重命名文件并同步标签页，已登记文件同时更新数据库；内容页标题重命名也会移动磁盘文件并同步已打开的 `.multae` 标签页；空标题、路径分隔符和重名会被拒绝；工具栏为单行，目录/Tree、自动预览、插件动作（如 Notes 的「生成note」）、保存、展开编辑、收起预览并排；工具栏「展开编辑」与「收起预览」同级，可分别收起正文或预览并至少保留一侧；工具栏的 `Tree` 按钮切换到由正文 Markdown 标题派生的块视图：左侧显示块树（不显示文件本身），右侧默认显示 1 个对比栏，并始终有一个当前浏览栏（标题显示“N 个对比栏 · 当前 #k”）；点击块树节点会用该块替换当前栏，点击已在栏中的块或点击卡片会切换当前栏；右键块树节点可加入或移出对比栏、删除块及其子块；最多并排 3 栏，拖动分栏之间的分隔条可调整宽度；点当前卡片的铅笔按钮可编辑单个块的标题和正文，内容格式不变，工具栏保存会先自动提交当前编辑块再写盘，并保持编辑器打开，标题行冲突会用红色提示并要求显式转义；块视图的「撤销应用」只撤销最近一次块编辑，移动/删除块也可撤销；卡片右上角的「×」只移除该对比栏，不修改正文；在块树节点右键「删除块及其子块」可物理删除；工具栏「目录」按钮显示正文左侧的目录树；目录由 Markdown ATX 标题（`#` 数量为层级）实时派生，不写入文件；点击节点可同时定位编辑器和预览，编辑区收起时只定位预览、不展开编辑区。目录不显示文件本身；顶部「+」新建一级标题，每行右侧的「+」新建该节点的子节点，第 6 级禁用；点「+」会自动展开编辑区并选中新标题的占位文字。工具栏的 `目录` 与 `Tree` 是两个互斥视图：`目录` 显示正文目录树，`Tree` 显示块树与右侧对比卡片。文件标签列表显示在右栏「详情」中，可直接点击标签或展开添加标签；输入不存在的新名称时可点「创建」直接新建并挂接；目录不显示文件本身。编辑器底部的资源池栏默认收起为一行「▸ 资源池 · N 项」，点击展开主资源池和备用资源池管理本次会话的媒体，再点标题行收起；点击资源池、工具栏按钮、拖拽或 Ctrl+V 都能把媒体放进资源池并在光标处插入 token。添加视频、音频或大文件时标签页显示加载提示并暂时锁定；保存大宗正文/媒体时也只在当前标签页显示遮罩，后台写盘，其他标签页不受影响；删除正文引用后媒体仍留在资源池；卡片上的「备用」可手动移入备用资源池，两池共用会话编号；保存只写引用媒体，保存后主池中未引用的媒体被移除，备用池不落盘、退出即清空；正文中的 `{{category:<file_id>}}` 文件引用也进入资源池/备用池，但保存只保留 token 文本、不复制文件，Carpe 预览里点击该卡片会在新标签页打开对应文件；文件不能引用自身，保存会拒绝，内容页和文件右键菜单的「复制 ID」可取得这个数字。每次保存前会以硬链接保留上一版 `.multae`（默认 3 版/7 天）；快照自动保留，不提供工具栏入口。Markdown 有 KaTeX/代码预览，默认先看预览，工具栏「展开编辑」显示正文分栏；预览默认手动刷新；非法 token 以红色波浪线提示，保存时按 token 出现顺序重编号。视频/音频/大附件通过本机 HTTP 端点流式读取，不整体读入内存，播放与进度拖动不会因文件体积而膨胀。
 超过 64MB 的视频首次打开会在后台生成 720p30 流畅预览代理（NVDEC/NVENC，失败回退软件编码）；生成完成前视频位置显示占位，不播放原始 8K 流，完成后自动切换并缓存到 `~/.cache/category/multae-proxies/`（按源路径、packet 长度/CRC 命名，保存后不会重复生成）。原视频不修改，保存和外部打开仍用原文件。

## 加入文件

左栏添加按键的「加入文件…」（命令面板中为「加入文件…」）调用系统文件选择器。选择后会把文件复制到受管 `file/default/` 默认文件库并登记，成功后打开文件页；原文件保留，`file/default/` 不在目录页显示。同名文件不会覆盖，会提示已存在；受管 `file/` 里已登记的文件不能通过这个入口重复加入。复制或登记失败时会清理本次产生的文件，不留下半成品。

## PDF 导入

左栏添加按键的「导入…」（命令面板中为「导入文件…」）可以导入 PDF：选择文件后自动识别并推荐「论文 PDF」或「一般 PDF」模板，可调整是否提取图片、输出文件名和附加标签；转换在后台执行，成功后写入受管 `file/`、登记并打开生成的 `.multae`。目标文件已存在、PDF 没有文字层或缺少 poppler 时会保留对话框并给出错误，不会留下半成品。

命令行入口仍然可用。`tools/pdf_to_multae.py`（兼容入口，核心在 `category_app/pdf_to_multae.py`）把 PDF 转成 category 的 `.multae`：文字用 `pdftotext -raw` 提取并整理成 Markdown；内嵌图片用 `pdfimages` 提取、按 SHA256 去重后作为 MEDIA packet 按阅读顺序插入正文，标签使用全局「图 N」，不写页码标记。第一页的 affiliation、correspondence、proceedings/copyright、代码链接和 arXiv 元数据会汇总到开头的「出版与脚注信息」段，不再散落在正文中间。

```bash
# 输出到 PDF 同目录
.venv/bin/python tools/pdf_to_multae.py paper.pdf

# 写入 category 受管 file/ 并登记到数据库，之后在文件页打开
.venv/bin/python tools/pdf_to_multae.py paper.pdf --register
```

需要 `poppler-utils`（`pdftotext` / `pdfimages`）和 Pillow。`--register` 只接受受管根内的输出；`--no-images` 只提取文字，`--force` 覆盖已有输出，`--min-pixels`/`--min-area`/`--max-image-size`/`--max-images` 控制图片过滤。扫描版 PDF 没有文字层，需要先 OCR；脚本会明确报错而不是生成空文档。

## 本地备份

设置页的「本地备份」可以立即创建一份带时间戳的本地快照；也可以从命令行执行：

```bash
.venv/bin/python tools/local_backup.py
.venv/bin/python tools/local_backup.py --output /media/usb/category-backups
.venv/bin/python tools/local_backup.py --no-history --no-vectors
```

备份目录包含：

- `database.dump`：PostgreSQL custom-format dump；
- `files/`：受管 `file/` 根；
- `history/`：文件历史（可选）；
- `vectors/`：语义向量（可选）；
- `manifest.json`：格式版本、应用 schema 版本、清单、数量和 dump 的 SHA-256。

需要 `pg_dump`（PostgreSQL 客户端）；恢复还需要同版本的 `pg_restore`。备份先写入临时目录，全部成功后才改名为
`category-backup-<时间戳>`；目标目录不能位于受管 `file/`、历史或向量目录内。
备份不包含应用配置、opener、插件和模型文件。

设置页的「恢复备份…」选择备份目录后，应用会先自动备份当前库，再退出并在下次
启动时恢复数据库、受管文件、历史和向量。恢复请求写在
`~/.config/category/restore-request.json`，启动成功后自动删除。

也可以停止应用后从命令行恢复（必须加 `--yes`）：

```bash
.venv/bin/python tools/restore_local_backup.py ~/category-backups/category-backup-20260101-120000 --yes
.venv/bin/python tools/restore_local_backup.py ... --yes --no-history --no-vectors
.venv/bin/python tools/restore_local_backup.py ... --yes --no-safety-backup
```

命令默认先在 `~/category-backups` 创建当前库的安全备份；`--no-safety-backup`
跳过它。恢复会覆盖当前数据库和文件，恢复前请确认目标备份正确。备份时用了
`--no-history`/`--no-vectors` 或 GUI 未选这些内容，对应目录不存在，恢复时跳过。

## 清空当前知识库

设置页的「危险操作」里有「清空当前知识库…」。它删除全部文件记录、标签、关系、
历史版本和语义向量，并关闭已打开的文件标签页；设置、插件和 `file/default/`
目录本身保留。清空前会先在 `~/category-backups` 创建完整安全备份，备份失败
（包括 `pg_dump` 不可用）时不会删除任何内容。

确认窗口会显示当前文件/标签/关系数量，并要求输入固定短语「清空知识库」。
清空会同时重置配置中的实目录、虚目录和搜索树；备份不包含应用配置，所以恢复
备份不会带回这些根目录配置。语义索引重建进行中时入口会拒绝执行，避免后台
回填把旧向量写回来。

## 重编号

设置页的「危险操作」里有「重编号…」。它把文件和标签的编号压缩为从 1 开始的
连续整数，并在单个事务内同步所有引用：文件/标签挂接、文件关系、标签关系、
关系实例以及映射表；完成后重置 identity 序列。编号本身是持久化引用的一部分，
因此执行前会明确警告：所有旧的 `{{category:<id>}}` 引用会失效；已打开的文件/
标签内容页会被关闭（未保存的编辑会丢失）。应用会先在 `~/category-backups` 创建
一份完整安全备份（数据库、受管文件、历史和向量），备份失败时不会开始重编号；
完成后状态栏会显示安全备份路径，可随时通过「恢复备份…」回退。

重编号会清理关系图目录缓存和旧语义索引，并在后台重建语义索引；这样旧编号不会
继续命中缓存或向量。若语义索引正在重建，入口会拒绝执行。`cat_test` 集成检查：

```bash
CATEGORY_DSN=postgresql://.../cat_test python3 tools/test_renumber.py
```

## 诊断日志

不改变流程、需要记录的 UI/后台边界异常会写入 `$XDG_STATE_HOME/category/category.log`（1 MB 轮转，保留 3 份），包含操作上下文和 traceback；可用 `CATEGORY_LOG_PATH` 指定其他路径。正常关闭窗口、WebKit 尚未加载时的求值失败等预期情况只记 debug，不打扰界面。

## 验收

```bash
.venv/bin/category --doctor                                          # 环境/数据库/迁移/备份工具自检
CATEGORY_CONFIG=/tmp/c.json python3 -m category_app.app --selftest   # 构建/页面/搜索/标签页断言
CATEGORY_DSN=... PYTHONPATH=. python3 tools/acceptance.py            # 外键不变量、各页面读取、搜索冒烟
xvfb-run -a python3 tools/test_vim.py                                # Vim 引擎断言
python3 tools/test_history.py                                        # 快照/保留/草稿断言
python3 tools/test_multae.py                                         # .multae 容器读写/损坏检测/CLI 断言
xvfb-run -a .venv/bin/python tools/test_multae_view.py               # .multae 标签页冒烟测试
python3 tools/test_plugins.py                                        # 插件 API/命令命名空间/失败隔离
CATEGORY_DSN=postgresql://.../cat_test python3 tools/test_renumber.py  # 编号紧凑化/引用/sequence
.venv/bin/python tools/pdf_to_multae.py paper.pdf                    # PDF → .multae（需 poppler）
.venv/bin/python -m pytest -q                                       # 纯逻辑单测（无需 GTK/数据库）
```

`pytest.ini` + `tests/` 是纯逻辑测试层。CI 分为两个 job：`Unit tests` 安装 GTK/WebKit typelib 后跑 pytest；`PostgreSQL and GUI harnesses` 启动 PostgreSQL 16 service，创建一次性 `cat_test`，并在 Xvfb 下跑迁移、写入 action、重编号、Multae/历史、插件、Vim、Multae 查看器和 `--selftest`。依赖见 `requirements-dev.txt`；本地需要 GTK/WebKit/PostgreSQL 时按上面的命令准备。

## 基线

`PERF_TAGS=5000 PERF_FILES=2000 CATEGORY_DSN=... PYTHONPATH=. python3 tools/benchmark.py`：在一次性库上造数并测主要读取路径（会清空该库数据）。
