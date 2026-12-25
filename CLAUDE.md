## Agent skills

### Issue tracker

GitHub Issues: specs and tickets are issues on `danieljust/try-everything`, managed with `gh`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-role vocabulary (needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix), applied as GitHub labels. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Checks

GitHub Actions (`.github/workflows/checks.yml`) runs on every pull request: `ruff`, all tests, no skipped tests, and `scripts/check_tests.py changes`. Do not merge while it fails. Run the same locally before pushing:

```bash
bookings-api/.venv/bin/ruff check .
bookings-api/.venv/bin/python scripts/check_tests.py changes
```

**Taking a test away or weakening it needs a reason.** The script lists what was removed or altered. The agent that made the change writes one `test-change: <id> | <why>` line for each in the pull request description. A worker or subagent never approves its own reason: the main agent reads each one against the ticket, rejects those that only make the check pass, and lists the accepted ones for the user when reporting the merge.
