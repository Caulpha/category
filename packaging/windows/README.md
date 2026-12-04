# Windows 构建（Tkinter 前端）

这是第一版 Windows 入口，覆盖文件浏览/编辑/保存（撤销/重做、查找/替换、自动换行）、标签查看、增删与全局标签管理（新建普通/关系标签、重命名、删除）、文件/标签搜索，以及
文件关系/反向链接、轻量 Markdown 预览、可切换 1–3 跳的文件关系图、数据库备份/恢复，以及 `.multae` 的只读 Markdown 预览（媒体位置显示占位，并提供图片缩略图/打开按钮）。`.multae` 的内嵌媒体编辑不在 Windows 版范围内，只由 GTK 版提供；插件页面同样尚未移植。

## 前置

1. 安装官方 Python 3.12（勾选 **tcl/tk**）。
2. 安装 PostgreSQL 16 客户端/服务端，创建数据库：

   ```sql
   CREATE DATABASE category;
   ```

3. 安装 `pg_dump` 在 PATH，或设置 `CATEGORY_PG_DUMP`。

## 构建

在 PowerShell 中运行：

```powershell
.\packaging\windows\build.ps1
```

脚本会创建 `.venv-build`、安装项目本身和 PyInstaller，然后生成：

```text
dist\category-tk\category-tk.exe
dist\category-tk\_internal\
```

这是 one-folder 发行包，**必须整目录分发**，不能只复制 exe。需要压缩时：

```powershell
Compress-Archive -Path dist\category-tk -DestinationPath category-tk-windows.zip -Force
```

`category_tk.spec` 显式收集 `markdown_it` 和 `PIL`，因为共享的 `--doctor` 会检查它们；
不要从 `hiddenimports` 删除这两项。

## 首次运行

```powershell
.\dist\category-tk\category-tk.exe --doctor > doctor.txt 2>&1
Get-Content doctor.txt
.\dist\category-tk\category-tk.exe
```

`--doctor` 在旧版中文代码页（cp950）的终端中可能把部分中文显示为 `?`，但重定向到文件的内容是
UTF-8，可用记事本或 VS Code 查看。测试时应额外在 `--doctor` 文件输出中确认：
`Python packages: psycopg, markdown-it-py, Pillow`、`Tkinter`、`migrations` 三项为 `[ok]`。

首次启动若无法连接数据库，可在「数据库 → 设置数据库连接…」填写：

```text
postgresql://postgres:密码@127.0.0.1:5432/category
```

连接后会自动应用迁移。也可以先用 `--offline` 浏览/编辑受管文件。

## 已验收

在 Windows 11 企业评估版 LTSC 26100.1742（zh-TW）中验证过：

- 官方 Python 3.12 / Tk 8.6 安装；
- 编辑器撤销/重做、查找/替换与自动换行；
- one-folder exe 构建、`--doctor`（含 UTF-8 回退）、离线启动；
- 连接 PostgreSQL 后导入外部文件、文件打开/编辑/保存、文件重命名（磁盘与数据库同步）、删除到系统回收站、标签新增、标签管理（普通/关系标签、重命名、删除），以及文件/标签/正文搜索；
- 文件关系与反向链接：添加/移除关系、双向列表、双击关系目标打开文件；
- 设置对话框增删实目录，保存后文件树和正文搜索使用新目录；
- 删除当前文件到系统回收站，并移除数据库登记；
- 轻量 Markdown 预览（标题/列表/代码/引用）；
- 当前文件的 1–3 跳关系图（双击节点打开目标文件）；
- `.multae` 只读预览：正文 Markdown + 媒体占位，图片缩略图/媒体打开，打开时不修改容器；
- Windows 原生 `pg_dump` 备份、`pg_restore` 恢复、`verify_backup`，以及 Tk「数据库 → 立即备份…/恢复备份…」目录选择。

未验证代码签名和 MSI/安装器。


## 数据位置

- 配置：`%APPDATA%\category\config.json`
- 受管文件：`%LOCALAPPDATA%\category\file`
- 历史：`%LOCALAPPDATA%\category\history`
- 日志：`%LOCALAPPDATA%\category\category.log`

## 当前限制

- 需要用户自行安装和启动 PostgreSQL（不捆绑数据库）。
- Tk 前端的关系图只展示文件之间的 1–3 跳关系，不含标签图/虚目录图；Markdown 预览是轻量文本渲染，不包含 KaTeX/嵌入媒体。
- `.multae` 在 Tk 前端只做只读预览；图片以缩略图展示，视频/PDF 用系统默认程序打开。Windows 版不做内嵌媒体编辑、不保存或改写容器，这是固定的产品范围。
- 这不是完整的功能对等版本；GTK 版仍是主界面。
