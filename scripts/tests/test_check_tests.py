"""The validator, run against small throwaway git repositories."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "check_tests.py"
ORIGINAL = '''import pytest


def test_adds():
    assert 1 + 1 == 2
    assert 2 + 2 == 4


def test_refuses():
    with pytest.raises(ValueError):
        int("x")
'''


def run(folder, *args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=folder, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@localhost", *args], cwd=tmp_path, check=True,
                       capture_output=True)

    (tmp_path / "app" / "tests").mkdir(parents=True)
    (tmp_path / "app" / "tests" / "test_sums.py").write_text(ORIGINAL)
    (tmp_path / "app" / "pytest.ini").write_text("[pytest]\n")
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-qm", "base")
    return tmp_path


def change(repo, old, new, path="app/tests/test_sums.py"):
    file = repo / path
    text = file.read_text()
    assert old in text
    file.write_text(text.replace(old, new))


def test_untouched_and_added_tests_pass(repo):
    change(repo, "def test_refuses", "def test_new():\n    assert True\n\n\ndef test_refuses")
    assert run(repo, "changes", "--base", "main").returncode == 0


@pytest.mark.parametrize("old, new, finding", [
    ("def test_adds", "def helper_adds", "removed app/tests/test_sums.py::test_adds"),
    ("    assert 2 + 2 == 4\n", "", "weakened app/tests/test_sums.py::test_adds"),
    ("== 4", "> 0", "weakened app/tests/test_sums.py::test_adds"),
    ("pytest.raises(ValueError)", "pytest.raises(Exception)", "weakened app/tests/test_sums.py::test_refuses"),
])
def test_taking_something_away_needs_a_reason(repo, old, new, finding):
    change(repo, old, new)
    reply = run(repo, "changes", "--base", "main")
    assert reply.returncode == 1
    assert f"test-change: {finding} |" in reply.stdout


def test_a_deleted_file_and_a_changed_setting_are_reported(repo):
    (repo / "app" / "tests" / "test_sums.py").unlink()
    change(repo, "[pytest]\n", "[pytest]\naddopts = -k nothing\n", "app/pytest.ini")
    out = run(repo, "changes", "--base", "main").stdout
    assert "removed app/tests/test_sums.py::test_refuses" in out
    assert "changed app/pytest.ini" in out


def test_a_written_reason_is_accepted_and_a_token_one_is_not(repo):
    change(repo, "    assert 2 + 2 == 4\n", "")
    reasons = repo / "reasons.md"
    reasons.write_text("test-change: weakened app/tests/test_sums.py::test_adds | because\n")
    assert run(repo, "changes", "--base", "main", "--reasons", "reasons.md").returncode == 1
    reasons.write_text("- test-change: weakened app/tests/test_sums.py::test_adds | the second sum repeats the first\n")
    reply = run(repo, "changes", "--base", "main", "--reasons", "reasons.md")
    assert reply.returncode == 0
    assert "the second sum repeats the first" in reply.stdout


@pytest.mark.parametrize("inside, code", [
    ("", 0), ('<skipped message="no Chrome"/>', 1), ('<skipped type="pytest.xfail"/>', 1),
])
def test_any_skip_fails(tmp_path, inside, code):
    (tmp_path / "report.xml").write_text(f'<testsuites><testsuite><testcase name="t">{inside}</testcase>'
                                         "</testsuite></testsuites>")
    assert run(tmp_path, "skips", "report.xml").returncode == code


def test_an_empty_report_fails(tmp_path):
    (tmp_path / "report.xml").write_text("<testsuites/>")
    assert run(tmp_path, "skips", "report.xml").returncode == 1
