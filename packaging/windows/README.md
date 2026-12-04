# Windows 构建（Tkinter 前端）

这是第一版 Windows 入口，只覆盖安全的文件浏览/编辑/保存；标签、关系、搜索和
渲染预览仍在 GTK 版中，后续通过共享服务层逐步移植。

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

产物：`dist\category-tk\category-tk.exe`。

## 首次运行

```powershell
.\dist\category-tk\category-tk.exe --doctor
.\dist\category-tk\category-tk.exe
```

首次启动若无法连接数据库，可在「数据库 → 设置数据库连接…」填写：

```text
postgresql://postgres:密码@127.0.0.1:5432/category
```

连接后会自动应用迁移。也可以先用 `--offline` 浏览/编辑受管文件。

## 数据位置

- 配置：`%APPDATA%\category\config.json`
- 受管文件：`%LOCALAPPDATA%\category\file`
- 历史：`%LOCALAPPDATA%\category\history`
- 日志：`%LOCALAPPDATA%\category\category.log`

## 当前限制

- 需要用户自行安装和启动 PostgreSQL（不捆绑数据库）。
- Tk 前端尚不支持标签、关系、搜索、图形视图和 Markdown 预览。
- 这不是完整的功能对等版本；GTK 版仍是主界面。
