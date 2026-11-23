# `.multae` v0 容器

`.multae` 是单文件、多 packet 的容器。v0 只负责**存储与索引**，不解释图片/音频/视频，也不做时间线、叠加、压缩或加密。每个 packet 是一段完整内容（Markdown、JPEG、MP3、MP4……），不切分成帧。

格式核心在 `category_app/multae.py`，CLI 在 `tools/multae_cli.py`。

## 文件布局

```text
文件头（64 字节）
format 表
role 表
packet 表
payload 区
```

全部整数小端序；字符串 UTF-8，不带结尾 NUL。三张表紧接文件头，payload 紧接 packet 表。

## 文件头

```text
magic[8]               "MULTAE\0\0"
version: u16            1
flags: u16              预留，v0 为 0
header_size: u32        64
format_count: u16
role_count: u16
packet_count: u32
format_table_offset: u64
role_table_offset: u64
packet_table_offset: u64
payload_offset: u64
header_crc32: u32
reserved: u32
```

`header_crc32` 覆盖文件头和后续三张表；计算时先把该字段置 0。所有 offset 都相对于文件起始位置。

## format 表

```text
format_id: u16
mime_len: u16
mime: bytes
```

`format_id = 0` 保留给 `application/octet-stream`。未知格式新增表项，原样保存 MIME，不丢数据。viewer/editor 按 MIME 选择解码器。

## role 表

```text
role_id: u8
name_len: u8
name: bytes
```

标准 role：

```text
0 unknown
1 body
2 caption
3 cover
4 attachment
5 diagram
6 transcript
```

自定义 role 从 7 起分配；role 只影响 UI/呈现位置，不参与解码器选择。

## packet 表

```text
packet_id: u32
offset: u64
length: u64
format_id: u16
role_id: u8
flags: u8
crc32: u32
```

- packet 表顺序即文档顺序；
- `packet_id` 稳定唯一，0 保留；
- `offset/length` 指向 payload 原始字节；
- `crc32` 覆盖该 packet 的 payload；
- `flags` 预留给压缩/加密/时间线，v0 为 0。

## 校验规则

打开时只读文件头和表，不加载 payload。解析阶段拒绝：

- magic/version/header size 不正确；
- 表 offset 不连续、越界或指向 payload；
- 表项数量与文件头不一致；
- 重复的 format/role/packet id；
- 未知 format/role 引用；
- payload 越界、非空 packet 区间重叠；
- header CRC 不匹配。

`reader.read_packet()` 和 `reader.verify()` 还会逐个校验 packet CRC。

## Python API

```python
from category_app.multae import MultaeReader, NewPacket, write_multae

write_multae(
    "book.multae",
    [
        NewPacket(data=b"# 标题", format="text/markdown", role="body"),
        NewPacket(source="cover.jpg", format="image/jpeg", role="cover"),
    ],
)

with MultaeReader("book.multae") as reader:
    for packet in reader.packets:
        print(packet.packet_id, reader.format_of(packet), reader.role_of(packet))
    text = reader.read_packet(1)
```

`NewPacket(source=...)` 在写入时按块读取，不要求调用方把大媒体读进内存。`replace_packet()` 和 `append_packet()` 会保留已有 packet 的顺序和 id，v0 通过重写整个容器实现。

## CLI

```bash
python3 tools/multae_cli.py list book.multae
python3 tools/multae_cli.py list book.multae --json
python3 tools/multae_cli.py extract book.multae 2 /tmp/cover.jpg
python3 tools/multae_cli.py verify book.multae
python3 tools/multae_cli.py replace book.multae 1 new.md --mime text/markdown
python3 tools/multae_cli.py append book.multae photo.jpg --role cover
```

## 在 category 中查看/编辑

```bash
python3 -m category_app.app --multae book.multae
```

文件页对 `.multae` 显示「打开 .multae」，打开内置标签页。标签页不再显示左侧 packet 列表：文本 packet 按顺序成为正文块；非文本 packet 以 `{{multae:<packet_id>}}` 锚点插入文本光标处，预览在锚点位置渲染：

- 文本 packet：GtkSourceView 编辑，左侧始终显示行号，Ctrl+S/「保存」写回；Markdown 同时显示 WebKit 预览（KaTeX、Pygments 代码高亮、代码复制）；开启 Vim 模式时每个文本块底部有独立的 Vim 命令/模式提示栏；
- 源码区：锚点文本被 invisible tag 隐藏，并在同一位置放一个紧凑 chip；图片显示缩略图，视频/音频/文件显示图标、序号和 MIME，`×` 从正文移除锚点；媒体独占行不画行号；源码 chip 可拖动排序；
- 图片：预览中直接显示；拖动右下角改宽度，悬停工具条可左/中/右对齐；
- 视频：预览中显示首帧封面和「双击播放」遮罩，双击后启用 HTML 播放器（数据经 Blob URL 加载）；
- 音频和其他格式：显示可点击的文件标记，点击用外部程序打开。

媒体块悬停时显示工具条（含拖动柄）；图片块可拖动排序，任意媒体块可用 `×` 从正文移除该媒体并删除对应 packet。编辑区始终是源码，预览区负责渲染，不做 WYSIWYG。锚点可带可选元数据：`{{multae:<id>|w=320|align=center}}`，`w` 为 80–1600 CSS 像素，`align` 为 `left`/`center`/`right`；缩放和对齐按钮会改写这串元数据，因此仍可用文本方式精调。

工具栏「＋ 文本 / 图片 / 视频 / 文件」、拖拽或 Ctrl+V 粘贴可以追加 packet，并自动在活动文本光标处写入锚点；无文本 packet 时先创建空 Markdown 文本。旧容器中未被引用的媒体，首次打开会补到最后一个 Markdown 文本末尾并标记未保存，保存后写入。工具栏「校验」检查全部 CRC；「重新载入」从磁盘重读。0 字节文件打开时会自动写成一个合法空容器，之后可直接添加文本。关闭有未保存文本修改的标签页会确认。

## v0 限制

- 不压缩、不加密；
- 不存时间线/叠加/固定帧；
- 不支持追加写或局部更新，保存是临时文件 + 原子替换；
- `replace_packet()` 为了重写容器会读入非目标 packet；后续可在 writer 中改为按源文件切片流式复制。

测试：

```bash
python3 tools/test_multae.py
```
