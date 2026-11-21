"""数据层验收：不变量、界面读取冒烟与简单基线。"""
from __future__ import annotations

import sys
import time

from category_app import config, db, semantic, service


def main() -> int:
    failures = 0

    def check(name, fn):
        nonlocal failures
        try:
            detail = fn()
            print(f"PASS {name}" + (f" — {detail}" if detail else ""))
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"FAIL {name} — {exc}")

    with db.connect() as conn:
        def orphans():
            rows = db.one(
                conn,
                """
                select
                  (select count(*) from category.file_tag ft
                     left join category.file f on f.file_id = ft.file_id
                     left join category.tag t on t.tag_id = ft.tag_id
                   where f.file_id is null or t.tag_id is null) as file_tag,
                  (select count(*) from category.tag_rel r
                     left join category.tag s on s.tag_id = r.src
                     left join category.tag d on d.tag_id = r.dst
                     left join category.tag rel on rel.tag_id = r.rel
                   where s.tag_id is null or d.tag_id is null or rel.tag_id is null) as tag_rel,
                  (select count(*) from category.file_rel r
                     left join category.file s on s.file_id = r.src
                     left join category.file d on d.file_id = r.dst
                     left join category.tag rel on rel.tag_id = r.rel
                   where s.file_id is null or d.file_id is null or rel.tag_id is null) as file_rel
                """,
            )
            bad = sum(int(v) for v in rows.values())
            if bad:
                raise AssertionError(f"孤立引用 {rows}")
            return "所有外键引用有效"

        def counts():
            row = db.one(
                conn,
                """
                select (select count(*) from category.file) files,
                       (select count(*) from category.tag) tags,
                       (select count(*) from category.file_tag) file_tags,
                       (select count(*) from category.tag_rel) tag_edges,
                       (select count(*) from category.file_rel) file_edges
                """,
            )
            return " · ".join(f"{k}={v}" for k, v in row.items())

        check("数据完整性", orphans)
        check("数据规模", counts)
        check("标签读取", lambda: f"{len(service.list_tags(conn))} 个标签")
        check("文件页读取", lambda: f"{len(service.list_files(conn))} 个文件")
        check("基础搜索", lambda: f"{len(service.basic_search(conn, 'a')['files'])} 个文件命中")
        check(
            "关系搜索",
            lambda: f"{len(service.relation_search(conn, 'a', {'file_tag'}))} 条",
        )

        started = time.perf_counter()
        for _ in range(20):
            service.list_tags(conn)
        elapsed = (time.perf_counter() - started) / 20 * 1000
        print(f"INFO list_tags 平均 {elapsed:.2f} ms")

    cfg = config.Config()
    state = semantic.status(cfg)
    print(f"INFO 语义搜索：{state['available']} · {state['reason'] or state['backend']}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
