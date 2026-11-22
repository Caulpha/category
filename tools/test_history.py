import sys, tempfile, time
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
    # clear
    store.clear()
    assert store.versions(path)==[]
    print("history ok")
