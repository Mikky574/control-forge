"""Freecall background service and stdio entry points."""
import argparse
import sys
from control_forge.freecall import bridge


def main():
    parser = argparse.ArgumentParser()
    role = parser.add_mutually_exclusive_group(required=True)
    role.add_argument("--desktop", type=int)
    role.add_argument("--mcp", action="store_true")
    role.add_argument("--stream", action="store_true")
    parser.add_argument("--name", default="Agent")
    args = parser.parse_args()
    if args.desktop:
        from control_forge.freecall.runtime import Desktop
        def output(state):
            sys.stdout.buffer.write((bridge.dump(state)+"\n").encode())
            sys.stdout.buffer.flush()
        Desktop(args.desktop, output).run()
    else:
        bridge.run_agent(args.name, args.stream)


if __name__ == "__main__":
    main()
