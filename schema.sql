-- schema.sql — 首次安装的兼容入口。
-- 会执行 versioned migration 001；不会删除已有 schema。
-- 已有数据库升级请用：
--   python -m category_app.migrate
\set ON_ERROR_STOP on
\ir migrations/001_initial.sql
