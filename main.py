"""Keep the original staff bot entry point and deployment working directory."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    bot = Path(__file__).resolve().parent / "apps" / "staff-bot"
    sys.path.insert(0, str(bot))
    runpy.run_path(str(bot / "main.py"), run_name="__main__")
