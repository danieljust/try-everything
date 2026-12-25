# Building a software factory and running 50 agents

Researched 2026-12-25. Sources are marked **[read]** (page opened) or **[search]** (seen only as search summaries; check before relying on exact numbers).

## Short answer

A software factory is a pipeline around coding agents: a work queue, isolated workspaces, automatic checks, a merge gate, and feedback into the instructions.

Running 50 agents is easy to start and hard to use. The limit is how many independent tasks you have and how fast results can be verified and merged. Build the checks first, then raise the number.

## The pipeline

| Station | What it does | Minimum version |
|---|---|---|
| Intake | Turns requests into small specs with acceptance criteria | GitHub issues with `ready-for-agent` |
| Planner | Splits work into tasks that touch different files, and records blockers | You plus one agent; GitHub issue dependencies |
| Dispatcher | Gives each free slot one unblocked task | A script |
| Workers | One task, one isolated checkout, one pull request | Cloud sessions or git worktrees |
| Checks | Tests, lint, type check, security scan | CI that must pass |
| Reviewer | A fresh agent that did not write the code | A second session on the pull request |
| Merge gate | Merges one at a time against the latest main | You, then a merge queue |
| Learning | Repeated mistakes become a test, lint rule or instruction | CLAUDE.md and hooks |

## What the evidence says

**Anthropic, C compiler with 16 agents [read]** ([source](https://www.anthropic.com/engineering/building-c-compiler))
- About 2,000 sessions over two weeks, just under $20,000, about 100,000 lines of Rust.
- No orchestrator. Each agent ran in its own container, in a loop, and claimed a task by writing a lock file and pushing it to a shared git repository.
- Test quality was the main work. Test output was kept short and easy to search, with a fast mode that ran a sample.
- When the work was one big task (compiling the Linux kernel), all 16 agents fixed the same bug and overwrote each other. Using GCC as a known-good reference split it into independent pieces.
- Stricter CI was needed because new features kept breaking old ones. The author reports that the result still has significant limits.

**Cursor, hundreds of agents [search]** ([source](https://cursor.com/blog/scaling-agents))
- Equal peers coordinating among themselves failed: conflicts, duplicated work, drift, risk-averse agents.
- What worked better was roles: planners create tasks, workers only finish their task, a judge decides whether to run another cycle.

**Stripe "Minions" [search]** ([InfoQ](https://www.infoq.com/news/2026/03/stripe-autonomous-coding-agents/))
- Over 1,300 pull requests a week, each in a disposable isolated machine.
- Fixed workflows mix deterministic steps (lint, tests) with agent steps. Humans review every pull request.

**StrongDM, no human code review [search]** ([Simon Willison](https://simonwillison.net/2026/Feb/7/software-factory/))
- Acceptance scenarios are kept where the coding agents cannot see them, like a holdout set.
- Outside services are replaced by behavioural clones so tests can run without limits.
- Critics question dropping review for security software.

**Review is the bottleneck [search]**
- A working paper on 655 firms reports about 36% more pull requests per worker and about 2 more days to merge, twelve months after adopting coding agents ([CodeRabbit summary](https://coderabbit.ai/blog/ai-coding-agents-are-changing-the-economics-of-code-review); CodeRabbit sells AI review).
- LinearB reports agent pull requests waiting 5.3 times longer for pickup ([source](https://linearb.io/resources/ai-code-review-bottleneck)).

## Operating many agents with Claude Code

From the official docs **[read]**: [parallel agents](https://code.claude.com/docs/en/agents), [agent teams](https://code.claude.com/docs/en/agent-teams), [workflows](https://code.claude.com/docs/en/workflows), [cloud sessions](https://code.claude.com/docs/en/claude-code-on-the-web).

| Method | Scale | Use it for |
|---|---|---|
| Subagents | Inside one session | Side research and contained subtasks |
| Agent teams (experimental) | Docs suggest starting with 3-5 | Work where agents need to talk; no worktree isolation |
| Dynamic workflows | 16 concurrent by default, settable to 256; 1,000 agents per run | Fan-out such as migrations and audits |
| `/batch` | 5 to 30 worktree-isolated subagents | One large change split into pieces |
| Cloud sessions (`claude --cloud "..."`) | No cap stated; shares your account rate limits | Independent tasks, one pull request each |

For 50 independent tasks, use cloud sessions with a dispatcher. For one repeated change across many files, use a workflow.

A dispatcher sketch (**untested**). It passes only the issue number, so issue text never reaches the shell.

```bash
#!/usr/bin/env bash
# Usage: ./dispatch.sh 3
gh issue list --label ready-for-agent --limit "${1:-3}" --json number --jq '.[].number' |
while read -r n; do
  gh issue edit "$n" --remove-label ready-for-agent || continue
  claude --cloud "Implement GitHub issue #$n. Add tests, run them, open a pull request. If the spec is unclear, comment on the issue and stop." </dev/null ||
    gh issue edit "$n" --add-label ready-for-agent
done
```

It does not check blockers, so label only unblocked issues. On a public repository, control who can apply the label and read the issue before you do: the agent follows its text.

## Cost and review load at 50

These are rough estimates, not measurements.

- The compiler project averaged about $90 per agent per day ($20,000 / 14 days / 16 agents). At that rate 50 agents running nonstop is about **$4,500 a day**, at that project's API prices.
- Normal interactive use is far lower: the [costs page](https://code.claude.com/docs/en/costs) gives about $13 per developer per active day in enterprises **[search]**.
- If each of 50 agents opens 3 pull requests a day (an assumption) and you spend 10 minutes on each, that is **25 hours of review a day**.

## Ramp-up plan

Move to the next step only when the measure holds.

| Step | Agents | Add | Move on when |
|---|---|---|---|
| 0 | 1 | CI, setup script, one command that runs all tests | A fresh session can run the tests unaided |
| 1 | 1-3 | Specs with acceptance criteria, reviewer agent | Most pull requests merge with little rework |
| 2 | 5-10 | Dispatcher, blocker tracking, merge queue | Review waits stay under a day; main stays green |
| 3 | 10-50 | Planner agent, risk tiers for review, budget cap, dashboards | Cost per merged pull request and revert rate stay flat |

Track: merged pull requests, share merged without rework, review wait time, reverts, and cost per merged pull request.

## For this repository

- There is no CI workflow (`.github` is absent). Add one that runs the `bookings-api` and `voice-try` tests. This is the first job.
- The issue labels and tracker conventions are already a usable intake queue.
- The open issues listed today are mostly `ready-for-human`, and the codebase is small. More than 2-3 agents here would mostly collide or wait.

## Not covered

- Cursor, Stripe and Simon Willison's pages could not be opened from this session.
- No figures found for account rate limits at 50 concurrent sessions. Check your plan before scaling.
