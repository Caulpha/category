# category

单机单用户的知识库：文件、标签、关系，以及由它们派生的目录与虚目录。

当前是**重建版**：旧实现（expdb / category 第一版）已全部移除，数据库为空。
设计与契约先于代码：

- `GUI.md` —— 界面与交互设计，以它为准。
- `DESIGN.md` —— 数据模型、应用层状态、service 接口草案。
- `category_app/` —— 新实现，进行中。

## 技术基线

| 项 | 当前 |
|---|---|
| 语言 | Python 3.12 |
| 界面 | GTK 4（PyGObject） |
| 数据库 | PostgreSQL 16，库名 `category`（空库） |
| 应用状态 | `~/.config/category/config.json`，`CATEGORY_CONFIG` 可覆盖 |
| 语义向量 | LanceDB（未接入） |
