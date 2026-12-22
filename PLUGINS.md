# Category 插件 API

Category 的插件接口从 **API_VERSION 1** 开始，当前修订为 **API_REVISION 1.5**；1.1 只增加可选能力和生命周期钩子，1.2 增加插件设置、Notes 生成与 `.multae` 工具栏动作，1.3 增加页面内嵌 `.multae` 编辑器和页面文档保存/关闭接入，1.4 增加主题查询、共享语义颜色 token 和页面主题刷新，1.5 增加插件页面可选的编辑页/预览切换能力，不破坏旧插件。目标不是让插件直接操作 GTK 窗口，而是给插件一组稳定的“意图”接口：打开文件、打开标签、刷新、提示。这样主窗口以后继续拆分或改版时，插件不需要跟着重写。

## 插件如何被发现

插件是一个普通 Python distribution，在自己的 `pyproject.toml` 里声明 entry point：

```toml
[project.entry-points."category.plugins"]
hello = "hello_plugin"
```

安装后启动 Category，应用会在窗口创建后加载 `category.plugins` 组里的每个入口。入口可以指向：

- 一个带 `activate(context)` 函数的模块；
- 一个带 `activate(context)` 方法的类（应用会无参实例化）；
- 一个直接接收 `context` 的可调用对象。

加载失败不会阻止应用启动；错误会写入状态栏，并在插件管理器中保留。

## 最小插件

```python
# hello_plugin/__init__.py

def activate(context):
    def hello():
        context.host.notify("Hello from a Category plugin")

    context.register(
        "hello",
        "插件：打个招呼",
        hello,
        detail="最小插件示例",
    )
```

装好后按 `Ctrl+K`，命令面板里会出现「插件：打个招呼」。命令 id 会自动命名空间化为 `hello.hello`，避免和内置命令或其它插件冲突。

## PluginContext

```python
@dataclass
class PluginContext:
    plugin_name: str       # entry point 名
    host: Host             # 窄宿主接口
    commands: CommandRegistry
    pages: PageRegistry    # 页面贡献

    def register(ident, title, run, *, detail="", enabled=None, shortcut_key=None) -> Command
    def register_page(ident, title, factory, *, on_close=None) -> PageSpec
```

建议始终用 `context.register(...)`，而不是直接往 `context.commands` 里塞 `Command`。`register` 会：

- 把 id 变成 `<plugin_name>.<ident>`；
- 拦截重复 id；
- 返回注册后的 `Command`。

`shortcut_key` 预留给以后统一分配快捷键；当前第三方插件不建议抢占全局快捷键，优先使用命令面板。

## 页面贡献

插件除了注册命令，还可以注册一个页面工厂。页面会以普通标签页打开，命令面板会自动出现「打开插件页面：<title>」。

```python
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

def activate(context):
    def build(page_context):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(Gtk.Label(label="来自插件"))
        return box

    context.register_page("dashboard", "插件面板", build)
```

`register_page(ident, title, factory)` 的规则和命令一致：页面 id 自动变成 `<plugin>.<ident>`。`factory(page_context)` 应返回：

- 一个 `Gtk.Widget`；或
- `(Gtk.Widget, side_factory)`，其中 `side_factory()` 返回右栏控件。

`PageContext` 只包含 `plugin_name` 和 `host`（`PageHost` 协议），不包含主窗口。页面在打开时构建；按 `Ctrl+R` 或「刷新当前标签页」时会再次调用工厂，在原标签页内重建。工厂应只做轻量构建，不要把长期状态放在页面控件里；需要保留的状态放到插件自己的模块变量或命令中。

`on_close` 是可选清理回调。关闭该标签页时调用；若返回 `False` 可阻止关闭（例如页面还有未保存内容），抛异常会提示错误并保留标签页。刷新页面不会触发 `on_close`。

如果插件同时注册了页面和自定义命令，建议用 `context.host.open_page("demo.dashboard")` 打开，而不是重复实现标签页逻辑。

## Host 接口（API_VERSION 1）

```python
class PageHost(Protocol):
    def open_file(self, file_id: int, *, new_tab: bool = True) -> None: ...
    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None: ...
    def open_editor(self, path: str) -> None: ...
    def open_multae(self, path: str) -> None: ...
    def embed_multae(
        self, path: str, *, read_only: bool = False, lock_title: bool = False,
        show_editor: bool = False, on_saved=None,
    ) -> object: ...
    def refresh(self) -> None: ...
    def notify(self, message: str) -> None: ...
    def list_tags(self) -> list[dict[str, object]]: ...
    def plugin_settings(self, name: str) -> dict[str, object]: ...
    def update_plugin_settings(self, name: str, values: dict[str, object]) -> None: ...

    @property
    def theme(self) -> str: ...
    def theme_tokens(self) -> dict[str, str]: ...

class Host(PageHost, Protocol):
    def open_page(self, page_id: str) -> None: ...
    def list_files(self) -> list[dict[str, object]]: ...
    def create_multae_note(
        self, path: str, *, copy_tags: bool = True, copy_edges: bool = True,
        tag_id: int | None = None, file_id: int | None = None,
    ) -> str: ...
```

`list_tags()` / `list_files()` 是只读快照，返回数据库行的普通字典；插件用它发现 `tag_id` / `file_id`，再调用 `open_tag` / `open_file`。不要缓存这些行，数据可能在两次调用之间变化。

### 主题与共享颜色

`host.theme` 返回当前实际生效的主题（`light` 或 `dark`；配置为“跟随系统”时已解析）；`host.theme_tokens()` 返回语义颜色字典，键包括 `paper`、`surface`、`surface_muted`、`ink`、`ink_soft`、`muted`、`line`、`accent`、`accent_soft`、`on_accent`、`gold`、`gold_soft`、`danger` 等。插件样式应读取这些 token，而不是写死颜色，这样系统明暗切换时仍能跟随应用。

插件页面控件可以实现一个可选的 `apply_theme()` 方法。主题变化（包括“跟随系统”检测到桌面配色变化）时，Category 会调用已打开页面的 `apply_theme()`；页面应在其中用 `context.host.theme` / `theme_tokens()` 重新生成并加载 CSS provider。之后 `context.host.embed_multae()` 内嵌的预览会自动跟随主题，无需插件另写一套 Markdown 样式。新建页面时直接使用当前的 `host.theme` 和 token 即可。内置 Diem 与 per 插件都采用这一约定。

### 在页面内嵌入 `.multae` 编辑器

`embed_multae(path, *, read_only=False, lock_title=False, show_editor=False, on_saved=None)` 返回一个可直接放进插件页面的 `Gtk.Widget`。它和普通 `.multae` 标签页使用同一个编辑器、预览和保存链路，但由插件页面自己布局；`open_multae()` 仍然打开独立标签页。返回值实现 `PageDocument` 协议，暴露 `dirty` 属性和 `save()` 方法。

- `read_only=True` 隐藏编辑区、工具栏、outline 和媒体池，只保留渲染预览，适合历史只读内容。
- `lock_title=True` 隐藏并禁用文档标题输入框，避免内嵌文档被重命名。
- `show_editor=True` 以编辑区展开、目录收起的写作视图开始（预览仍展开；工具栏的“目录”按钮可以重新显示目录）。
- `on_saved` 在文档保存成功后于主线程调用，可用于刷新插件自己的导航或日历。

如果插件页面自身也暴露 `dirty` 属性和 `save()` 方法（即实现 `PageDocument` 协议），窗口的 `Ctrl+S` 会调用页面的 `save()`，关闭该插件页标签时也会先检查 `dirty` 并提示未保存修改。注意页面刷新会重建页面，因此需要把长期状态放在插件自己的数据/模块中。

插件页面还可以实现可选的 `PageViewControls` 协议：暴露 `toggle_editor()` 和 `toggle_preview()` 方法后，窗口的 `Ctrl+E`（收起/展开编辑页）与 `Ctrl+Q`（收起/展开预览）命令会转交给当前插件页面。方法返回 `False` 时表示当前页面无法切换对应区域，应用会给出状态提示；旧插件无需实现。内置 Diem 用它把快捷键转给当天内嵌的 multae 编辑器；编辑切换只对可编辑日生效，只读日的预览切换仍然可用。

### `.multae` 工具栏动作

插件可以为每个 `.multae` 内容页注册一个按钮：

```python
def activate(context):
    context.register_multae_action(
        "generate", "生成note", run_action,
        enabled=lambda: context.host.plugin_settings("demo").get("enabled", True),
    )
```

`run_action` 收到 `MultaeActionContext(plugin_name, path, file_id)`。`enabled` 返回 `False` 时按钮隐藏；插件设置页保存后，已打开的 `.multae` 页会立即刷新按钮可见性。

`plugin_settings(name)` / `update_plugin_settings(name, values)` 读写该插件自己的配置节，值会持久化到应用配置。页面工厂拿到的 `PageHost` 也包含这两个方法和 `list_tags`，因此设置页无需接触窗口或数据库。

约束：

- 所有方法都在 GTK 主线程调用；插件命令本身也在主线程执行。
- 大计算、网络或磁盘任务请插件自己放到线程/进程，再通过 `GLib.idle_add` 回到主线程更新 UI。
- `host` 故意不暴露 `Window`、`Gtk.Widget`、数据库连接或私有方法。需要新能力时，应新增 Host 方法，而不是让插件拿窗口。
- 页面工厂可以返回 GTK 控件，因为自定义页面本来就需要 GTK；但工厂拿到的仍然只有 `PageContext`，不能借机拿到 `Window`。页面拿到的 `PageHost` 比命令的 `Host` 少一个 `open_page`，避免页面递归打开插件页面。
- 不要依赖 `category_app.app.Window` 的以下划线开头的方法；它们不是 API。

## 插件数据与备份

插件需要持久化数据时，应把数据放在默认插件数据目录：

```text
${XDG_DATA_HOME:-~/.local/share}/category/plugins/<entry-point-name>/
```

该目录由插件自己创建和管理，应用不会自动清理。当前不提供统一的路径 API；如果插件支持自己的环境变量覆盖路径，覆盖后的数据不在全局备份的自动扫描范围内。

Category 的本地备份会扫描默认插件数据目录下所有 `*.sqlite3`，用 SQLite 的 backup API 生成一致快照写入备份的 `plugins/`，在清单中记录相对路径、字节数和 SHA-256；恢复时写回对应数据库，并清理目标数据库旧的 `-wal`/`-shm`/`-journal` 文件。备份不包含插件代码、缓存副本、非 SQLite 文件，也不包含插件放在其它位置的数据。

## 生命周期

1. `Window` 创建并注册内置命令；
2. `App.do_activate()` 调用 `Window.load_plugins()`；
3. 每个插件调用一次 `activate(context)`；
4. 插件注册的命令进入命令面板和 registry；
5. 窗口关闭时调用 `PluginManager.close()`，对每个插件对象调用可选的 `deactivate()`；异常记录为插件失败，不阻止退出。

插件命令抛异常时会被 `PluginContext.register` 捕获，并通过 `host.notify` 显示「插件命令失败（<plugin>）：<类型>: <消息>」，不会让命令面板或主窗口崩溃。这只隔离异常，不是安全沙箱。

当前没有插件热重载。重新安装/升级插件后重启应用。

## 安全边界

插件是本地 Python 代码，拥有与应用相同的进程权限；这不是沙箱。只安装可信插件。以后如果要做插件市场，需要在分发层做签名/审核，而不是假设 `PluginContext` 能限制 Python 权限。

## 测试

`tools/test_plugins.py` 用假 entry point 覆盖：

- 函数插件和类插件；
- 命令命名空间；
- 命令执行和命令异常隔离；
- 页面注册、页面命名空间和 `on_close`；
- `PageDocument` 页面文档协议与 `PageViewControls` 可选切换协议；
- 单个插件异常不影响其它插件；
- 重复命令/页面 id 被报告为失败；
- `deactivate` 在关闭时调用。

新增 Host 方法或修改 `PluginContext` 时，请同步更新此测试、`API_VERSION` 和 `API_REVISION`。
