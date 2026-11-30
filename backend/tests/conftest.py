"""测试环境：把数据目录指到临时目录，避免污染真实 data/。"""

from __future__ import annotations

import os
import tempfile

# 必须在导入 app.config 之前设置——settings 在模块导入时就固化了路径
os.environ["APP_DATA_DIR"] = tempfile.mkdtemp(prefix="novel-test-")
os.environ["APP_ENV"] = "test"
