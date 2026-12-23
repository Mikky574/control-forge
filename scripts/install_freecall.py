"""Install the standalone Freecall ZCode extension from this checkout."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from control_forge.desktop.freecall import install_plugin


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", default="", help="ZCode.exe or a supported ZCode CLI path")
    args = parser.parse_args()
    install_plugin(args.cli)
    print("Freecall 已登记。请在 ZCode 执行「重新加载扩展」，再点击输入栏的 Freecall。")


if __name__ == "__main__":
    main()
