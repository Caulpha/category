# Windows 构建（Tkinter 前端）

这是第一版 Windows 入口，覆盖文件浏览/编辑/保存（撤销/重做、查找/替换、自动换行）、标签查看、增删与全局标签管理（新建普通/关系标签、重命名、删除）、文件/标签搜索，以及
文件关系/反向链接、轻量 Markdown 预览、可切换 1–3 跳的文件关系图、数据库备份/恢复，以及 `.multae` 的只读 Markdown 预览（媒体位置显示占位，并提供图片缩略图/打开按钮）。`.multae` 的内嵌媒体编辑不在 Windows 版范围内，只由 GTK 版提供；插件页面同样尚未移植。

## 前置

构建机只需要官方 Python 3.12（勾选 **tcl/tk**），以及 Microsoft Visual C++
2015-2022 Redistributable (x64)。最终用户不需要安装 PostgreSQL 或 VC++ 运行时：
`build.ps1` 会下载并校验 PostgreSQL 17.5 的 Windows 二进制，并把
`vcruntime140.dll`、`vcruntime140_1.dll`、`msvcp140.dll` 一并放入
`_internal\pgsql\bin`。构建机需要能访问 `get.enterprisedb.com`；离线构建可先下载
`postgresql-17.5-1-windows-x64-binaries.zip`，再运行
`python packaging\windows\fetch_postgres.py --archive <zip>`。如果运行时 DLL 不在
System32，可用 `--vc-runtime-dir` 指定包含它们的目录。

## 构建

在 PowerShell 中运行：

```powershell
.\packaging\windows\build.ps1
```

脚本会创建 `.venv-build`、安装项目本身和 PyInstaller、下载 PostgreSQL 运行时，
然后生成：

```text
dist\category-tk\category-tk.exe
dist\category-tk\_internal\pgsql\
dist\category-tk-windows.zip
```

这是 one-folder 发行包，**必须整目录（或整个 zip）分发**，不能只复制 exe。

`category_tk.spec` 显式收集 `markdown_it`、`PIL`，并在 `pgsql\bin` 存在时把整个
`pgsql` 目录作为数据文件带进 `_internal`；不要从 `hiddenimports` 删除前两项。

## 首次运行

```powershell
.\dist\category-tk\category-tk.exe --doctor > doctor.txt 2>&1
Get-Content doctor.txt
.\dist\category-tk\category-tk.exe
```

`--doctor` 在旧版中文代码页（cp950）的终端中可能把部分中文显示为 `?`，但重定向到文件的内容是
UTF-8，可用记事本或 VS Code 查看。测试时应额外在 `--doctor` 文件输出中确认：
`Python packages: psycopg, markdown-it-py, Pillow`、`Tkinter`、`migrations`、
`内置 PostgreSQL` 为 `[ok]`。

第一次启动会显示首启向导：

- **使用内置数据库（推荐）**：在 `%LOCALAPPDATA%\category\pgsql` 初始化私有集群，
  创建 `category` 数据库并应用迁移；只监听 `127.0.0.1` 的随机空闲端口。
- **连接已有的 PostgreSQL**：输入 DSN，程序会先连接并应用迁移，成功后才保存。
- **稍后设置**：进入离线模式，只浏览/编辑文件，不连接数据库。

内置服务在关闭窗口后保留运行，方便下次启动直接复用；需要停止时运行
`category-tk --stop-embedded`。卸载/迁移数据前也应先停止它。

也可以先用 `--offline` 浏览/编辑受管文件；用 `CATEGORY_DSN` 可强制使用外部数据库，
`CATEGORY_PG_BIN` 可覆盖内置 PostgreSQL 的 `bin` 目录，`CATEGORY_PG_DATA` 可覆盖数据目录。

## 已验收

在 Windows 11 企业评估版 LTSC 26100.1742（zh-TW）的虚拟机中验证过：

- 首启向导默认选中「使用内置数据库」；继续后自动初始化 PostgreSQL 17.5、
  创建 `category` 数据库并应用 `001`–`003` 迁移，窗口显示「已连接」。
- 关闭后再次启动复用同一集群；`category-tk.exe --stop-embedded` 可停止服务，
  再启动会重新拉起。
- 打开文件并保存后，数据库中出现对应的 `category.file` 记录；中文 UI、
  `--doctor`、UTF-8 报告输出正常。
- 发行包内 `_internal\pgsql\bin` 含 `initdb.exe`、`pg_ctl.exe`、`pg_dump.exe`
  以及 `vcruntime140.dll`、`vcruntime140_1.dll`、`msvcp140.dll`。

尚未验证代码签名、MSI 安装器和自动更新。

内置启动由 Python 父进程调用 `pg_ctl start`；Windows 上不能让 postgres 子进程继承
父进程的 stdout/stderr 管道，否则 `pg_ctl` 已退出、Python 的管道读取仍不会结束，
启动会永久挂起。`embedded_db._start_server()` 因此用 `capture=False` 把输出接到
`DEVNULL`，失败时只读取 `pgsql.log` 末尾作为诊断。

## 数据位置

- 配置：`%APPDATA%\category\config.json`
- 受管文件：`%LOCALAPPDATA%\category\file`
- 历史：`%LOCALAPPDATA%\category\history`
- 日志：`%LOCALAPPDATA%\category\category.log`
- 内置 PostgreSQL：`%LOCALAPPDATA%\category\pgsql`（数据目录与 `pgsql-connection.json`）

## 当前限制

- 内置 PostgreSQL 当前为 one-folder 捆绑（约 130 MB 未压缩），还没有 MSI/安装器和代码签名；内置服务不会随窗口退出，需 `--stop-embedded` 停止。
- Tk 前端的关系图只展示文件之间的 1–3 跳关系，不含标签图/虚目录图；Markdown 预览是轻量文本渲染，不包含 KaTeX/嵌入媒体。
- `.multae` 在 Tk 前端只做只读预览；图片以缩略图展示，视频/PDF 用系统默认程序打开。Windows 版不做内嵌媒体编辑、不保存或改写容器，这是固定的产品范围。
- 这不是完整的功能对等版本；GTK 版仍是主界面。
