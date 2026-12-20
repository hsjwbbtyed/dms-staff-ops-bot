import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]          # apps/ops-console
ROOT = HERE.parents[1]                              # 仓库根目录（机器人的 app 包）
for p in (str(ROOT), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("CONSOLE_AUDIT_DB", str(Path(tempfile.mkdtemp()) / "audit.db"))
os.environ.setdefault("ADAPTER", "mock")
