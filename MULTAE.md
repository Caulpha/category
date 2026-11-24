# `.multae` 文件格式 v1

`.multae` 是单文件、顺序 packet 的文档容器：文本和媒体按文档顺序排列，不存全局表、不存持久 packet id、不存 offset 数组。格式核心在 `category_app/multae.py`，CLI 在 `tools/multae_cli.py`。

“v1”是设计叫法，wire 版本号是 **2**；v0 文件（wire 版本 1）仍可只读打开。

## 文件布局

```text
文件头（64 字节）
packet 1 头（64 字节）+ MIME/title/role/meta 字符串
packet 2 头 + 字符串
...
payload 区（所有 packet 的 payload 按 packet 顺序连续排列）
```

全部整数小端序；字符串 UTF-8，不带结尾 NUL。文件头里的 `payload_offset` 指向 payload 区起点；每个 packet 头里的 `payload_offset` 指向自己的 payload。

## 文件头

```text
magic[8]               "MULTAE\0\0"
version: u16            2
flags: u16              预留，当前为 0
header_size: u32        64
packet_count: u32
first_packet: u64       64
payload_offset: u64     payload 区起点
header_crc32: u32      覆盖文件头 + 所有 packet 头/字符串
reserved: 24 bytes
```

`header_crc32` 计算时先把该字段置 0。header CRC 覆盖从文件头到 `payload_offset` 的元数据，不覆盖 payload。

## packet 头

```text
kind: u8                1 = TEXT，2 = MEDIA
flags: u8               预留
header_size: u16        64
mime_len: u16
title_len: u16
role_len: u8
meta_len: u16
reserved: u8
payload_offset: u64
payload_length: u64
payload_crc32: u32
reserved: 32 bytes
```

字符串依次是 MIME、title、role、meta。MIME 决定解码器；title 是显示名；role 是语义角色（body/cover/caption/attachment…）；meta 存 `w=320|align=center` 这类呈现选项。

## 文本锚点

文本 packet 的 payload 是 UTF-8 文本。媒体位置用**单个 supplementary PUA 标量**表示：

```text
U+F0000 .. U+FFFFF  共 65,536 个
```

- 每个标量对应一个内存媒体项；编号按会话内顺序分配，落盘时重新紧凑编号；
- 一个标量在 UTF-8 里是 4 字节，在 UTF-16 里是一个代理对（4 字节），在 UTF-32 里是一个码元（4 字节）；正常 UTF 转换即可，不存 token 表；
- 文件里不存 U+FFFC 前缀、不存 offset 数组；位置就是标量在文本中的位置；
- 编辑器用 `Gtk.TextTag(invisible=True)` 隐藏标量，在源码区原位置放一个 chip；预览在标量位置渲染图片/视频/文件。预览默认手动更新：工具栏「自动预览」关闭时，编辑后需点「刷新预览」；保存会重建预览。
- 渲染层永远看不到标量，读到文本后先剥离；保存时按标量切块，媒体按出现顺序写回；
- 复制含标量的选区时，媒体也复制一份，分配新标量，不共享；在 viewer 中把含媒体引用的文本粘贴到正文时，会先复制引用到的媒体，再插入新标量；
- 没有标量引用的媒体在保存时丢弃；删除媒体时同时删除正文里的标量。

CLI、调试和旧 viewer 兼容层把标量显示成 `{{multae:<会话内 id>|meta}}`；这只是**呈现语法**，不是磁盘格式，也不是持久 id。

## 保存语义

- 普通编辑器语义：Ctrl+S/「保存」原子重写整个容器，不做每键落盘，没有正式 `commit`/`confirm` 阶段；
- 临时文件 + fsync + `os.replace`；失败不破坏原文件；
- 多个 TEXT packet 读取时拼接成一个编辑缓冲；保存时按文本/媒体顺序重新切分；
- 未引用媒体不写入；临时 orphan 只允许在 viewer 的“先追加媒体、再插入标量”中间步骤存在；
- 媒体标题默认文件名或“媒体 N”；
- 视频播放属于 viewer，不属于格式层；可外部播放或独立进程播放。

## Python API

```python
from category_app.multae import (
    MediaItem, MultaeReader, token_for_index, write_v1_document,
)

text = "# 标题\n\n" + token_for_index(0) + "\n"
write_v1_document(
    "book.multae",
    text,
    [MediaItem(data=open("cover.jpg", "rb").read(),
               mime="image/jpeg", title="封面", role="cover")],
)

with MultaeReader("book.multae") as reader:
    print(reader.version)                 # 2
    for packet in reader.packets:
        print(packet.packet_id, reader.format_of(packet), reader.role_of(packet))
    print(reader.read_packet(1).decode()) # 呈现语法，含 {{multae:...}}
```

低层编辑函数 `replace_packet()`、`append_packet()`、`delete_packet()` 对 v1 文件同样可用；它们内部按顺序重写，会丢弃未引用媒体（`append_packet` 追加媒体时保留临时 orphan）。

## CLI

```bash
python3 tools/multae_cli.py list book.multae
python3 tools/multae_cli.py list book.multae --json
python3 tools/multae_cli.py extract book.multae 1 /tmp/body.md
python3 tools/multae_cli.py verify book.multae
python3 tools/multae_cli.py replace book.multae 1 new.md
python3 tools/multae_cli.py append book.multae photo.jpg --role cover
```

`extract` 输出的是呈现语法（`{{multae:<id>}}`），方便人读；`replace` 会再把它解析回标量。v1 的 id 只在当次打开会话内有效。

## 在 category 中查看/编辑

```bash
python3 -m category_app.app --multae book.multae
```

文件页对 `.multae` 显示「打开 .multae」。标签页没有左侧 packet 列表：

- 文本 packet 是正文，GtkSourceView 编辑，始终显示行号；Markdown 右侧 WebKit 预览；开启 Vim 后每个文本块底部有命令栏；
- 媒体不是独立块，而是在正文标量位置显示：图片直接显示，视频显示首帧封面、双击播放，音频/其他文件显示可点击图标；
- 源码区用 chip 隐藏标量：图片缩略图，视频/音频/文件图标；chip 可拖动排序，`×` 删除媒体；
- 图片可拖动右下角调整宽度、悬停工具条左/中/右对齐；媒体块有拖动柄，可排序；
- 工具栏「＋ 文本 / 图片 / 视频 / 文件」、拖拽、Ctrl+V 都插入到活动文本光标处；
- 编辑区始终是源码，预览区负责渲染，不做 WYSIWYG；预览不直接把 PUA 交给 Markdown/WebKit。

## 校验规则

打开时只读文件头和所有 packet 元数据，不加载 payload。解析阶段拒绝：

- magic/version/header size 不正确；
- header CRC 不匹配；
- packet 头越界、字符串长度/UTF-8 非法；
- payload 越界、非空 payload 重叠、payload 顺序倒退；
- packet kind 未知；
- payload CRC 不匹配（读取或 `verify()` 时）；
- 文本 payload 不是 UTF-8。

## 与 v0 的关系

- v0：文件头 + format/role/packet 表 + payload，文本中用 `{{multae:<packet_id>}}`，packet id 持久；
- v1：顺序 packet + 单标量，无全局表/持久 id；wire `version=2`；
- v0 文件仍可打开、导出、校验；v1 viewer 会把 v0 媒体自动补到正文末尾并标记未保存，保存后写成 v1；
- 不提供 v1 → v0 的降级，因为 v1 不保存持久 id 和表。

## 测试

```bash
python3 tools/test_multae.py
xvfb-run -a .venv/bin/python tools/test_multae_view.py
xvfb-run -a .venv/bin/python -m category_app.app --selftest
```
