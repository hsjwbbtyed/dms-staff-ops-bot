import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]          # apps/dms-customization
ROOT = HERE.parents[1]                              # 仓库根目录
for p in (str(ROOT / "packages" / "dms_core"), str(HERE)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ.setdefault("CONSOLE_AUDIT_DB", str(Path(tempfile.mkdtemp()) / "audit.db"))
os.environ.setdefault("ADAPTER", "mock")
