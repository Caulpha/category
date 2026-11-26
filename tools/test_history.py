import os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, "/home/caulpha/fructus/caulpha/category")
from category_app.history import HistoryStore
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp)/"hist"; store=HistoryStore(root); path=Path(tmp)/"a.md"; now=1_000_000
    for i in range(5):
        assert store.snapshot(path, f"v{i}", now=now+i, max_versions=3, max_days=2)
    versions=store.versions(path)
    assert len(versions)==3, versions
    assert store.read(path, versions[0]["hash"]) == b"v4"
    assert store.read(path, versions[-1]["hash"]) == b"v2"
    assert not store.snapshot(path, "v4", now=now+10, max_versions=3, max_days=2)
    # 超过天数但最新一份必须保留
    old=Path(tmp)/"old.md"
    store.snapshot(old, "old", now=now, max_versions=10, max_days=7)
    store.prune(old, max_versions=10, max_days=2, now=now+30*86400)
    assert len(store.versions(old)) == 1
    # 全局清理及 blob GC
    removed=store.prune_all(max_versions=3, max_days=2, now=now+10)
    print("removed", removed, "blobs", len(list((root/"blobs").glob("*/*.z"))))
    assert len(store.versions(path))==3
    assert len(store.versions(old))==1
    # 草稿
    store.save_draft(path, "draft\u4e2d\u6587", now=now)
    raw, meta = store.load_draft(path)
    assert raw.decode()=="draft中文"
    assert meta["size"]==len(raw)
    store.clear_draft(path)
    assert store.load_draft(path) is None
    # .multae 文件快照：硬链接旧 inode，保存替换后仍能恢复旧内容
    target=Path(tmp)/"doc.multae"
    target.write_bytes(b"A"*1000)
    assert store.snapshot_file(target, now=now, max_versions=2, max_days=7)
    assert not store.snapshot_file(target, now=now+1, max_versions=2, max_days=7)
    file_versions=store.file_versions(target)
    assert len(file_versions)==1
    first=store.file_snapshot_path(target, file_versions[0]["name"])
    assert first.read_bytes()==b"A"*1000
    replacement=Path(tmp)/"replacement"
    replacement.write_bytes(b"B"*2000)
    os.replace(replacement, target)
    assert store.file_snapshot_path(target, file_versions[0]["name"]).read_bytes()==b"A"*1000
    assert store.snapshot_file(target, now=now+2, max_versions=2, max_days=7)
    assert len(store.file_versions(target))==2
    assert store.prune_files(target, max_versions=1, max_days=7, now=now+3)==1
    assert len(store.file_versions(target))==1
    assert store.file_snapshot_path(target, store.file_versions(target)[0]["name"]).read_bytes()==b"B"*2000
    store.clear_files(target)
    assert store.file_versions(target)==[]
    # clear
    store.clear()
    assert store.versions(path)==[]
    print("history ok")
