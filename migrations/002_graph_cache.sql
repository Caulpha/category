-- 002_graph_cache.sql — 图目录缓存的失效代次。
--
-- 图目录的树只依赖 file_rel（以及文件显示名）；这里用触发器维护
-- 每个关系 tag 的 revision，应用层只在 revision 变化时重建整棵树。
-- revision 故意不建指向 tag 的外键：删除 tag 时级联删除 file_rel 的
-- 触发器仍需要能安全地递增它。

CREATE TABLE IF NOT EXISTS category.graph_revision (
    tag_id   BIGINT PRIMARY KEY,
    revision BIGINT NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS category.graph_meta_revision (
    id       BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),
    revision BIGINT NOT NULL DEFAULT 0
);

INSERT INTO category.graph_meta_revision (id, revision)
VALUES (TRUE, 0)
ON CONFLICT (id) DO NOTHING;

CREATE OR REPLACE FUNCTION category.bump_graph_revision(p_tag_id BIGINT)
RETURNS void
LANGUAGE plpgsql
AS $$
BEGIN
    IF p_tag_id IS NULL THEN
        RETURN;
    END IF;
    INSERT INTO category.graph_revision (tag_id, revision)
    VALUES (p_tag_id, 1)
    ON CONFLICT (tag_id) DO UPDATE
        SET revision = category.graph_revision.revision + 1;
END;
$$;

CREATE OR REPLACE FUNCTION category.file_rel_graph_revision()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM category.bump_graph_revision(NEW.rel);
    ELSIF TG_OP = 'DELETE' THEN
        PERFORM category.bump_graph_revision(OLD.rel);
    ELSE
        PERFORM category.bump_graph_revision(OLD.rel);
        IF NEW.rel IS DISTINCT FROM OLD.rel THEN
            PERFORM category.bump_graph_revision(NEW.rel);
        END IF;
    END IF;
    RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS file_rel_graph_revision ON category.file_rel;
CREATE TRIGGER file_rel_graph_revision
AFTER INSERT OR UPDATE OR DELETE ON category.file_rel
FOR EACH ROW
EXECUTE FUNCTION category.file_rel_graph_revision();

CREATE OR REPLACE FUNCTION category.bump_graph_meta_revision()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    INSERT INTO category.graph_meta_revision (id, revision)
    VALUES (TRUE, 1)
    ON CONFLICT (id) DO UPDATE
        SET revision = category.graph_meta_revision.revision + 1;
    RETURN NULL;
END;
$$;

-- 文件改名/移动/mime 变化会影响缓存里的节点显示；标签改名影响图根标题。
DROP TRIGGER IF EXISTS file_graph_meta_revision ON category.file;
CREATE TRIGGER file_graph_meta_revision
AFTER INSERT OR UPDATE OR DELETE ON category.file
FOR EACH STATEMENT
EXECUTE FUNCTION category.bump_graph_meta_revision();

DROP TRIGGER IF EXISTS tag_graph_meta_revision ON category.tag;
CREATE TRIGGER tag_graph_meta_revision
AFTER INSERT OR UPDATE OR DELETE ON category.tag
FOR EACH STATEMENT
EXECUTE FUNCTION category.bump_graph_meta_revision();
