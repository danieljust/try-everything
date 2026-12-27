"""Runs only the tests that the changed files can affect. Run the whole suite before committing.

    .venv/bin/python test_changed.py                    files changed since the last commit
    .venv/bin/python test_changed.py static/admin.css   these files
    .venv/bin/python test_changed.py --list             show the choice and run nothing

A file that no rule below knows about runs everything, so a new file is never skipped by mistake.
"""
import fnmatch
import subprocess
import sys
from pathlib import Path

PROJECT = Path(__file__).parent

# The first pattern that matches a changed file decides which test files it needs.
RULES = [
    ("static/admin.*", ["test_admin", "test_admin_browser", "test_lan"]),
    ("static/week.*", ["test_week_view", "test_week_browser", "test_voice_browser", "test_commands_browser",
                       "test_lan"]),
    ("commands.py", ["test_commands", "test_commands_browser", "test_voice_browser", "test_transcribe"]),
    ("speech.py", ["test_speech", "test_transcribe", "test_voice_browser"]),
    ("seed.py", ["test_seed"]),
    ("make_certificate.sh", ["test_tls_script", "test_lan"]),
    ("start_lan.sh", ["test_lan"]),
    ("*.md", []),
    ("*.DS_Store", []),
]


def tests_for(changed: list[str]) -> list[str] | None:
    """The test files to run for these paths (relative to this folder), or None for all of them."""
    chosen = set()
    for path in changed:
        if fnmatch.fnmatch(path, "tests/test_*.py"):
            if (PROJECT / path).exists():
                chosen.add(path)
            continue
        for pattern, names in RULES:
            if fnmatch.fnmatch(path, pattern):
                chosen.update(f"tests/{name}.py" for name in names)
                break
        else:
            return None
    return sorted(chosen)


def changed_files() -> list[str]:
    def git(*arguments):
        return subprocess.run(["git", *arguments], cwd=PROJECT, check=True, capture_output=True,
                              text=True).stdout.splitlines()

    return git("diff", "--name-only", "--relative", "--no-renames", "HEAD") + git(
        "ls-files", "--others", "--exclude-standard")


def main(arguments: list[str]) -> int:
    changed = [a for a in arguments if a != "--list"] or changed_files()
    tests = tests_for(changed)
    if tests == []:
        print("No tests are affected.")
        return 0
    print("Running: " + ("all tests" if tests is None else " ".join(tests)), flush=True)
    if "--list" in arguments:
        return 0
    return subprocess.run([sys.executable, "-m", "pytest", *(tests or [])], cwd=PROJECT).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
