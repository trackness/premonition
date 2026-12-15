import json
import sys
from pathlib import Path

from app.main import create_app

(path,) = sys.argv[1:]
schema = json.dumps(create_app().openapi(), indent=2, ensure_ascii=False)
Path(path).write_text(schema + "\n", encoding="utf-8")
