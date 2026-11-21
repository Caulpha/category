-- schema.sql —— category 的库结构（新项目，从空库创建）。
-- 用法：psql -v ON_ERROR_STOP=1 -h 127.0.0.1 -U caulpha -d category -f schema.sql
--
-- 不建目录表：目录是磁盘扫描结果。
-- 不建 opener 表：打开方式属于应用层配置。
-- 不物化对称边：只存一条，查询时展开。

DROP SCHEMA IF EXISTS category CASCADE;
CREATE SCHEMA category;
SET search_path TO category;

CREATE TABLE file (
    file_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sha256        TEXT,
    mime          TEXT,
    root_key      TEXT NOT NULL,
    rel_path      TEXT NOT NULL,
    original_name TEXT
);
-- 同一根下路径唯一；跨根允许同名，文件名全局唯一由应用层检查。
CREATE UNIQUE INDEX file_path_key ON file (root_key, rel_path);
-- 文件名全局唯一（不含目录）：应用层先查，数据库兜底。
CREATE UNIQUE INDEX file_original_name_key ON file (lower(original_name))
    WHERE original_name IS NOT NULL;
CREATE INDEX file_sha256_idx ON file (sha256) WHERE sha256 IS NOT NULL;

CREATE TABLE tag (
    tag_id   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tag_name TEXT NOT NULL,
    tag_info TEXT DEFAULT NULL
);
CREATE INDEX tag_name_lower_idx ON tag (lower(tag_name));

-- 关系本身也是 tag；四个标志描述关系语义。
CREATE TABLE relation (
    tag_id       BIGINT PRIMARY KEY REFERENCES tag (tag_id) ON DELETE CASCADE,
    transitive   BOOLEAN NOT NULL DEFAULT FALSE,
    reflexive    BOOLEAN NOT NULL DEFAULT FALSE,
    is_symmetric BOOLEAN NOT NULL DEFAULT FALSE,
    is_belong    BOOLEAN NOT NULL DEFAULT FALSE
);
CREATE UNIQUE INDEX relation_one_belong_idx ON relation (is_belong) WHERE is_belong;

-- 文件与标签之间只有挂接，没有关系类型。
CREATE TABLE file_tag (
    file_id BIGINT NOT NULL REFERENCES file (file_id) ON DELETE CASCADE,
    tag_id  BIGINT NOT NULL REFERENCES tag (tag_id) ON DELETE CASCADE,
    PRIMARY KEY (file_id, tag_id)
);
CREATE INDEX file_tag_tag_idx ON file_tag (tag_id, file_id);

CREATE TABLE tag_rel (
    src BIGINT NOT NULL REFERENCES tag (tag_id) ON DELETE CASCADE,
    dst BIGINT NOT NULL REFERENCES tag (tag_id) ON DELETE CASCADE,
    rel BIGINT NOT NULL REFERENCES relation (tag_id) ON DELETE CASCADE,
    PRIMARY KEY (src, dst, rel),
    CHECK (src <> dst)
);
CREATE INDEX tag_rel_dst_idx ON tag_rel (dst, rel);
CREATE INDEX tag_rel_rel_idx ON tag_rel (rel, src, dst);

CREATE TABLE file_rel (
    src BIGINT NOT NULL REFERENCES file (file_id) ON DELETE CASCADE,
    dst BIGINT NOT NULL REFERENCES file (file_id) ON DELETE CASCADE,
    rel BIGINT NOT NULL REFERENCES relation (tag_id) ON DELETE CASCADE,
    PRIMARY KEY (src, dst, rel),
    CHECK (src <> dst)
);
CREATE INDEX file_rel_dst_idx ON file_rel (dst, rel);
CREATE INDEX file_rel_rel_idx ON file_rel (rel, src, dst);

-- 外部导入的稳定 id 映射，保证重复导入幂等。
CREATE TABLE tag_map (
    source  TEXT   NOT NULL,
    ext_id  TEXT   NOT NULL,
    tag_id  BIGINT NOT NULL REFERENCES tag (tag_id) ON DELETE CASCADE,
    PRIMARY KEY (source, ext_id),
    UNIQUE (source, tag_id)
);

CREATE TABLE file_map (
    source  TEXT   NOT NULL,
    ext_id  TEXT   NOT NULL,
    file_id BIGINT NOT NULL REFERENCES file (file_id) ON DELETE CASCADE,
    PRIMARY KEY (source, ext_id),
    UNIQUE (source, file_id)
);
