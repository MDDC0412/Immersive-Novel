-- 0015：书籍封面（用户上传的图片，或由图像模型生成）
--
-- 只存相对 data/ 的路径；文件放在 data/images/<book_id>/cover-<随机>.<ext>，
-- 删书时随 images 目录一起清掉。孤儿扫描必须把这一列算进「图片引用」，
-- 否则封面会被当成没人引用的垃圾删掉。

ALTER TABLE books ADD COLUMN cover_path TEXT NOT NULL DEFAULT '';
