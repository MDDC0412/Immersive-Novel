"""把当前 app 的 OpenAPI 导出成文件，供前端生成类型。

为什么不直接让前端打 `/api/openapi.json`：改了 schema 但还没重启后端时，
前端生成的类型会落后一轮。走这个脚本可以「先导出、再生成」，不必重启。

用法（在 backend/ 下）：`python tools/dump_openapi.py`
"""

from __future__ import annotations

import json
from pathlib import Path

from app.main import app

target = Path(__file__).resolve().parents[2] / "data" / "openapi.json"
target.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=1), encoding="utf-8")
print("written:", target.resolve())
