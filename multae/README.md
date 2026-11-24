# multae

Standalone reader/writer and CLI for the sequential `.multae` container.  It
has no GTK dependency and is reused by `category_app` through a thin
compatibility shim.

```python
from multae import MediaItem, MultaeReader, token_for_index, write_v1_document

text = "# title\n\n" + token_for_index(0) + "\n"
write_v1_document("book.multae", text, [MediaItem(data=b"...", mime="image/png")])

with MultaeReader("book.multae") as reader:
    print(reader.version, len(reader.packets))
```

```bash
python3 -m multae list book.multae
python3 -m multae verify book.multae
python3 -m multae extract book.multae ./out --packet 1
python3 -m multae text book.multae
```

`multae/core.py` is the format implementation; `multae/cli.py` is the command
surface.  The file format is documented in `../MULTAE.md`.
