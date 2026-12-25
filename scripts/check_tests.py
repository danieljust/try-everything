#!/usr/bin/env python3
"""Deterministic checks on the tests themselves.

``changes`` compares the tests with the base branch and lists what was taken away: tests removed or renamed,
assertions removed or changed, and edits to the files that decide what gets checked. Each one needs a written reason:

    test-change: <id, exactly as printed> | <why>

The reasons are read from the PR_BODY environment variable, or from a file given with ``--reasons``. The script only
checks that a reason exists. Whether it is good enough is for the reviewing agent or person to decide.

``skips`` reads pytest's JUnit reports and fails if any test was skipped or marked as expected to fail.
"""

import argparse
import ast
import fnmatch
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from collections import Counter
from pathlib import Path

TEST_FILES = ["*/tests/*.py"]
GUARD_FILES = ["*pytest.ini", "*conftest.py", "*ruff.toml", "*pyproject.toml", ".github/*", "scripts/check_*.py"]
REASON = re.compile(r"^[\s>*-]*test-change:\s*(?P<id>[^|]+?)\s*\|\s*(?P<why>.+?)\s*$", re.MULTILINE)
MINIMUM_REASON = 15  # characters; shorter is not a reason


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def checks_in(node: ast.AST) -> Counter:
    """What a piece of test code verifies: assert statements, Playwright expectations and pytest.raises."""
    found = Counter()
    for child in ast.walk(node):
        if isinstance(child, ast.Assert):
            found[ast.dump(child.test)] += 1
        elif isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
            name = child.func.attr
            if name.startswith(("to_", "not_to_", "assert_")) or name in ("raises", "fail"):
                found[ast.dump(child)] += 1
    return found


def inventory(source: str) -> dict[str, Counter]:
    """Each function of a test file with its checks and decorators. ``<module>`` holds the file-wide marks."""
    functions: dict[str, Counter] = {}

    def visit(body, prefix=""):
        for node in body:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                checks = checks_in(node)
                for decorator in node.decorator_list:
                    checks[f"@{ast.dump(decorator)}"] += 1
                functions[prefix + node.name] = checks

    tree = ast.parse(source)
    visit(tree.body)
    marks = Counter(
        ast.dump(node.value) for node in tree.body
        if isinstance(node, ast.Assign) and any(getattr(target, "id", "") == "pytestmark" for target in node.targets)
    )
    if marks:
        functions["<module>"] = marks
    return functions


def findings(base: str) -> list[str]:
    """The ids of everything taken away or altered since the point where this branch left ``base``."""
    start = git("merge-base", base, "HEAD").strip()
    found = []
    for path in git("ls-tree", "-r", "--name-only", start).splitlines():
        test_file = matches(path, TEST_FILES)
        if not test_file and not matches(path, GUARD_FILES):
            continue
        before = git("show", f"{start}:{path}")
        current = Path(path)
        after = current.read_text() if current.is_file() else None
        if after == before:
            continue
        if matches(path, GUARD_FILES):
            found.append(f"{'removed' if after is None else 'changed'} {path}")
            continue
        old, new = inventory(before), inventory(after or "")
        for name, checks in old.items():
            if name not in new:
                if checks or name.startswith("test_") or ".test_" in name:
                    found.append(f"removed {path}::{name}")
            elif checks - new[name]:
                found.append(f"weakened {path}::{name}")
    return found


def check_changes(base: str, reasons_text: str) -> int:
    reasons = {m["id"].strip("` "): m["why"] for m in REASON.finditer(reasons_text)}
    missing = []
    for finding in findings(base):
        why = reasons.get(finding, "")
        if len(why) >= MINIMUM_REASON:
            print(f"explained: {finding}\n    {why}")
        else:
            missing.append(finding)
    if not missing:
        print("No unexplained test changes.")
        return 0
    print("\nTests or checks were taken away or altered without a reason. Add one line for each to the pull request")
    print("description, then let the reviewer decide whether it is justified:\n")
    for finding in missing:
        print(f"test-change: {finding} | <why this is right>")
    return 1


def check_skips(reports: list[str]) -> int:
    skipped, total = [], 0
    for report in reports:
        for case in ElementTree.parse(report).getroot().iter("testcase"):
            total += 1
            if case.find("skipped") is not None:
                reason = case.find("skipped").get("message", "")
                skipped.append(f"{case.get('classname')}::{case.get('name')}: {reason}")
    if not total:
        print("No tests were reported, so nothing was checked.")
        return 1
    if skipped:
        print(f"{len(skipped)} skipped test(s). Skips are not allowed:")
        print("\n".join(skipped))
        return 1
    print(f"{total} tests reported, none skipped.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    changes = commands.add_parser("changes", help="tests taken away or altered since the base branch")
    changes.add_argument("--base", default="origin/main")
    changes.add_argument("--reasons", help="a file holding the test-change lines (default: the PR_BODY variable)")
    skips = commands.add_parser("skips", help="fail on any skipped test")
    skips.add_argument("reports", nargs="+")
    args = parser.parse_args(argv)
    if args.command == "skips":
        return check_skips(args.reports)
    text = Path(args.reasons).read_text() if args.reasons else os.environ.get("PR_BODY", "")
    return check_changes(args.base, text)


if __name__ == "__main__":
    sys.exit(main())
