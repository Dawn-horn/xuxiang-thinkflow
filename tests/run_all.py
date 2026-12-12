"""Run ThinkFlow tests without external test dependencies."""

import argparse
import sys
import unittest
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

TESTS = Path(__file__).resolve().parent
sys.path[:0] = [str(TESTS), str(TESTS.parent)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sandbox", action="store_true", help="只运行离线记忆沙箱测试")
    args = parser.parse_args()
    if not args.sandbox:
        import test_core
        import test_parser
        test_parser.run_all()
        test_core.run_all()
    start = TESTS / "sandbox" if args.sandbox else TESTS
    suite = unittest.defaultTestLoader.discover(str(start), pattern="test_*.py", top_level_dir=str(TESTS))
    if not unittest.TextTestRunner(verbosity=2 if args.sandbox else 1).run(suite).wasSuccessful():
        raise SystemExit(1)
    print("记忆沙箱测试通过 ✓" if args.sandbox else "全部测试通过 ✓")


if __name__ == "__main__":
    main()
