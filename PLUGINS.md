# Category 插件 API

Category 的插件接口从 **API_VERSION 1** 开始。目标不是让插件直接操作 GTK 窗口，而是给插件一组稳定的“意图”接口：打开文件、打开标签、刷新、提示。这样主窗口以后继续拆分或改版时，插件不需要跟着重写。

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
    def register_page(ident, title, factory) -> PageSpec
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

如果插件同时注册了页面和自定义命令，建议用 `context.host.open_page("demo.dashboard")` 打开，而不是重复实现标签页逻辑。

## Host 接口（API_VERSION 1）

```python
class PageHost(Protocol):
    def open_file(self, file_id: int, *, new_tab: bool = True) -> None: ...
    def open_tag(self, tag_id: int, *, new_tab: bool = True) -> None: ...
    def open_editor(self, path: str) -> None: ...
    def open_multae(self, path: str) -> None: ...
    def refresh(self) -> None: ...
    def notify(self, message: str) -> None: ...

class Host(PageHost, Protocol):
    def open_page(self, page_id: str) -> None: ...
```

约束：

- 所有方法都在 GTK 主线程调用；插件命令本身也在主线程执行。
- 大计算、网络或磁盘任务请插件自己放到线程/进程，再通过 `GLib.idle_add` 回到主线程更新 UI。
- `host` 故意不暴露 `Window`、`Gtk.Widget`、数据库连接或私有方法。需要新能力时，应新增 Host 方法，而不是让插件拿窗口。
- 页面工厂可以返回 GTK 控件，因为自定义页面本来就需要 GTK；但工厂拿到的仍然只有 `PageContext`，不能借机拿到 `Window`。页面拿到的 `PageHost` 比命令的 `Host` 少一个 `open_page`，避免页面递归打开插件页面。
- 不要依赖 `category_app.app.Window` 的以下划线开头的方法；它们不是 API。

## 生命周期

1. `Window` 创建并注册内置命令；
2. `App.do_activate()` 调用 `Window.load_plugins()`；
3. 每个插件调用一次 `activate(context)`；
4. 插件注册的命令进入命令面板和 registry；
5. 应用退出时没有插件卸载回调。需要清理的资源请使用进程退出可自动回收的方式，或在后续 API 中增加生命周期钩子。

当前没有插件热重载。重新安装/升级插件后重启应用。

## 安全边界

插件是本地 Python 代码，拥有与应用相同的进程权限；这不是沙箱。只安装可信插件。以后如果要做插件市场，需要在分发层做签名/审核，而不是假设 `PluginContext` 能限制 Python 权限。

## 测试

`tools/test_plugins.py` 用假 entry point 覆盖：

- 函数插件和类插件；
- 命令命名空间；
- 命令执行；
- 页面注册和页面命名空间；
- 单个插件异常不影响其它插件；
- 重复命令/页面 id 被报告为失败。

新增 Host 方法或修改 `PluginContext` 时，请同步更新此测试和 `API_VERSION`。
