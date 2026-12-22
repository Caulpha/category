# `.multae` 文件格式 v1

`.multae` 是单文件、顺序 packet 的文档容器：文本和媒体按文档顺序排列，不存全局表、不存持久 packet id、不存 offset 数组。格式核心在可复用的 `multae/core.py`；`category_app/multae.py` 只是兼容导出层。CLI 为 `python3 -m multae`（旧的 `tools/multae_cli.py` 仍可用）。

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

- 每个标量对应一个内存媒体项；同一个标量可以在正文重复出现，重复引用同一媒体；编号按会话内顺序分配，落盘时重新紧凑编号；
- 一个标量在 UTF-8 里是 4 字节，在 UTF-16 里是一个代理对（4 字节），在 UTF-32 里是一个码元（4 字节）；正常 UTF 转换即可，不存 token 表；
- 文件里不存 U+FFFC 前缀、不存 offset 数组；位置就是标量在文本中的位置；
- 编辑器把标量显示成可见的 `{{multae:<会话内编号>}}`，不再隐藏成 chip，也允许直接输入/修改；合法编号显示为浓绿色，资源池缺失的编号显示为红色波浪线，悬停显示媒体详情或错误；
- 添加视频、音频、大文件或超过 512KB 的媒体时，标签页会显示“加载中”遮罩并暂时禁用该页交互；大文件在后台线程读取，完成后入池并插入 token。保存正文或媒体总量超过 512KB（或含流式媒体切片）时，同样显示该标签页的遮罩，但写盘在后台线程进行，其他标签页和侧栏仍可正常使用；完成后解除遮罩并更新标题/预览。
- 视频、音频和超过 32MB 的附件不读入 Python 内存：viewer 保存打开的文件描述符和 packet 偏移，用本地 HTTP 端点按需流式读取（普通 GET 返回 200 并流式发送，播放器请求的 `Range` 返回 206）。预览 HTML 不再 base64 内嵌大宗媒体，播放/拖动进度时内存不会随文件大小增长；用外部程序打开时才分块复制到临时文件。
- 超过 64MB 的视频首次打开时，viewer 在后台生成 720p30 H.264 流畅预览代理：优先 NVIDIA NVDEC/NVENC（HEVC 用 `hevc_cuvid`，失败回退软件 `libx264`），原视频不动，代理缓存到 `~/.cache/category/multae-proxies/`（按源文件路径、packet 长度/CRC 命名；保存导致 packet 偏移变化不会重复生成）。生成期间工具栏显示“流畅预览生成中…”，视频位置显示“流畅预览生成中…”占位而不播放原始 8K 流，避免用户误点后卡顿；不阻塞编辑，完成后自动把预览切到代理，之后打开直接使用缓存。生成 8K120 视频约需 1 分钟；代理只影响预览播放，保存、导出和外部打开仍使用原视频。
- 资源池分为「资源池」和「备用资源池」：前者是本次会话中可插入的媒体与 `{{category:<file_id>}}` 文件引用（包括正文暂时没有引用的项），后者是用户手动移入的项。删除正文中的 token 不会立即把媒体移入备用池，卡片仍留在资源池；点卡片上的「备用」才会移入备用池，「移回」或在备用卡片上点击插入会回到资源池。保存后，仍留在资源池、但正文没有引用的媒体会从会话中移除；备用池中的媒体不参与保存，继续保留到退出。媒体两池共用同一套会话编号，文件引用直接使用 category 的 `file_id`；`×` 才会真正从会话中移除；
- 预览默认手动更新：工具栏「自动预览」关闭时，编辑后需点「刷新预览」；保存会重建预览。刷新时旧预览保持可见，新正文通过脚本替换到已加载页面中，不重新创建 WebView，也不会先显示空白/黑屏；普通文档按顶层 block 缓存已渲染 HTML，编辑时只重渲染变化的 block（列表、引用、围栏代码等跨块结构回退局部或全量渲染）。渲染层读取 token 对应的资源池媒体，图片、视频和文件按位置显示；
- 保存时按 token 首次出现顺序重新编号，重复 token 只写一个 MEDIA packet；`{{category:<file_id>}}` 不写入 MEDIA packet，也不复制被引用的文件，正文只保留 token 文本；备用资源池中的项不写入文件，只保留在当前进程的会话里，退出即清空。保存完成后，主资源池中未被引用的媒体和文件引用会被移除，因此要保留的项应在保存前点「备用」；文件不能引用自身：保存时若出现 `{{category:<自己的 file_id>}}` 会拒绝并提示，预览中也不会把自身 token 显示成卡片。内容页或文件右键菜单的「复制 ID」可直接取得这个数字；
- 非法 token 不阻止保存，按普通文本原样写入；不支持转义，`{{multae:N}}` 是保留语法。

CLI、调试和旧文件兼容层仍可能显示 `{{multae:<会话内 id>}}`；这只是**呈现语法**，不是磁盘格式，也不是持久 id。旧文件里遗留的 `|w=...|align=...` 后缀在打开时迁移到 MEDIA meta，新编辑器不再把它写进 token。

## 保存语义

- 普通编辑器语义：Ctrl+S/「保存」原子重写整个容器，不做每键落盘；每次保存前会把当前磁盘文件硬链接为历史快照（默认保留 3 个版本/7 天，可在设置中调整），工具栏「历史」可查看和恢复；恢复前也会先保存当前版本。如果本次写入量不足原文件的 10%（尤其是空文档），viewer 会先弹出确认，防止误操作覆盖大文件；
- 临时文件 + fsync + `os.replace`；失败不破坏原文件；
- 多个 TEXT packet 读取时拼接成一个正文；保存时写回单个正文 TEXT packet 和按首次引用顺序排列的 MEDIA packet；
- 未引用媒体不写入；临时 orphan 只允许在 viewer 的“先追加资源、再插入标量”中间步骤存在；
- 媒体标题默认文件名或按 MIME 显示“图片/视频/音频/文件”；
- 视频播放属于 viewer，不属于格式层；可外部播放或独立进程播放。

## Python API

```python
from multae import (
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
python3 -m multae list book.multae
python3 -m multae json book.multae
python3 -m multae extract book.multae /tmp/out --packet 1
python3 -m multae text book.multae --output /tmp/body.md
python3 -m multae verify book.multae
python3 -m multae replace book.multae 1 new.md --role caption
python3 -m multae append book.multae photo.jpg --format image/jpeg --role cover
```

`extract` 输出的是呈现语法（`{{multae:<id>}}`），方便人读；`replace` 会再把它解析回标量。v1 的 id 只在当次打开会话内有效。

## 在 category 中查看/编辑

```bash
python3 -m category_app.app --multae book.multae
```

文件页对 `.multae` 显示「打开 .multae」。标签页没有左侧 packet 列表：

- 整个文档只有一个正文，GtkSourceView 编辑，始终显示行号；正文编辑区默认收起，预览占满宽度；工具栏「展开编辑」显示正文与预览分栏，再点「收起编辑」收回；开启 Vim 后底部只有一条 Vim 模式/命令提示栏；
- 正文直接显示可见 token `{{multae:<编号>}}`：合法 token 浓绿色，缺失资源的 token 红色波浪线；悬停合法 token 显示媒体详情/缩略图，悬停非法 token 显示错误；
- 编辑器下方是横向资源池和备用资源池，列出本次会话的媒体封面/标题/MIME/会话编号，以及 `{{category:<file_id>}}` 文件引用的标题、MIME 和大小；点击卡片在光标处插入 token，`×` 从会话移除；卡片上的复制按钮创建一个独立副本（可单独调整尺寸，不建立 fork 关系）。删除正文引用后媒体仍留在资源池；点「备用」可手动移入备用池，保存不会写入备用项；保存后主池中仍未引用的媒体/文件引用会被移除，退出应用后备用池清空；
- 资源池的「＋ 图片 / ＋ 视频 / ＋ 文件」、拖入文件、Ctrl+V 粘贴图片都会先把媒体放进资源池，再插入 token；复制普通文本不会自动复制媒体；
- 预览按 token 位置渲染图片/视频/文件；图片可点击放大查看（点击遮罩或按 Esc 关闭），拖动右下角调整宽度、悬停工具条左/中/右对齐；媒体块可拖动排序；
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
- v0 文件仍可打开、导出、校验；v1 viewer 会保留 v0 文本并把媒体放进资源池，只有正文已有的 token 才建立引用；保存时未引用的媒体不写入文件；保存后主池中未引用的媒体会被移除，只有手动移入备用池的媒体会继续留在会话中；
- 不提供 v1 → v0 的降级，因为 v1 不保存持久 id 和表。

## 测试

```bash
python3 tools/test_multae.py
xvfb-run -a .venv/bin/python tools/test_multae_view.py
xvfb-run -a .venv/bin/python -m category_app.app --selftest
```
