# Vates prototype entry point (the agent runtime).
import argparse
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(prog="Vates")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)
    if args.version:
        print("Vates 0.1.0-proto")
    else:
        print("Vates: prototype ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
