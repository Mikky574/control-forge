"""Source checkout and frozen application paths."""
from pathlib import Path
import sys


SOURCE_ROOT = Path(__file__).resolve().parents[1]
RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", SOURCE_ROOT))


def installation_dir():
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else SOURCE_ROOT
