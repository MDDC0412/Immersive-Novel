-- 朗读策略：读到「本章还有句子没预生成音频」时怎么办。
--
-- 取值：
--   NULL      跟随全局设置（app_settings.tts_playback_policy）
--   ask       每次询问（浏览器 / Edge / 云端按需，三选一）
--   browser   直接用浏览器本机朗读（零成本）
--   edge      用服务端 Edge-TTS（免费）
--   cloud     继续云端 TTS 按需合成（会计费）
ALTER TABLE books ADD COLUMN tts_policy TEXT;
