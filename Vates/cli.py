# Vates prototype entry point (the agent runtime).
# prototype entry point for Vates
import argparse
import sys

from .words import count_words


def greet(name):
    return f"hello, {name}"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="Vates")
    parser.add_argument("--version", action="store_true")
    parser.add_argument("args", nargs="*")
    ns = parser.parse_args(argv)
    if ns.version:
        print("Vates 0.1.0-proto")
    elif ns.args and ns.args[0] == "words":
        print(count_words(" ".join(ns.args[1:])))
    elif ns.args:
        print(greet(ns.args[0]))
    else:
        print("Vates: prototype ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
