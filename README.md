# stale-pass

A review passes the code that the reviewer read. If the code changes after that, the pass is
stale, and this Claude Code plugin says so before Claude finishes:

```text
stale-pass: the code has changed since it was passed.

code-reviewer finished at 00:09. After that, 1 file changed (+2 -1):
  src/price.js  +2 -1
The exact difference: /private/tmp/…/stale-pass-1-after-code-reviewer.patch

`npm test` passed at 00:09, on the code as it is now.

That pass belongs to the earlier code. Two honest ways to finish:
1. Send exactly this difference back to code-reviewer.
2. Or leave it, and begin the final report with it: what changed after which check,
   and that this check was not repeated.
```

This is from a real run on a toy project. Claude sent those three lines back, and the reviewer
turned them down: the new rounding made 1.005 into 1 instead of 1.01. The tests had passed. In
another run Claude chose the second way. It is held once for each pass, at most twice in one
answer, and never when nothing was reviewed or tested.

## Install

```text
/plugin marketplace add gatehousestudio1226/stale-pass
/plugin install stale-pass@stale-pass
/reload-plugins
```

It needs `bash`, `git` and `python3` 3.8 or newer, on macOS or Linux (Windows: use WSL).
To remove it, type `/plugin uninstall stale-pass@stale-pass` and choose to delete its data too.

The owner of [Build with Claude](https://github.com/davepoon/buildwithclaude), a public plugin
marketplace, read the hook and its scripts before adding version 1.0.0:
[the check](https://github.com/davepoon/buildwithclaude/pull/1249#issuecomment-8113877259).

## What counts

- **Reviewers:** subagents whose name says that they review, test, audit or verify, such as
  `code-reviewer`, and `general-purpose` ones with such a task on fresh work.
  `STALE_PASS_REVIEWERS` names the only ones that count instead.
- **Tests:** passed runs of `npm test`, `pytest`, `go test` and the like. `STALE_PASS_TESTS` adds yours.
- **Changes:** code that Git doesn't ignore. Not documents, pictures, other binaries, files over 1 MB,
  secrets, files behind a Git filter (LFS), leftovers of tools, or what others have committed. New
  tests are named and hold nobody. `STALE_PASS_IGNORE` leaves out more.

Each setting is a list with commas, in `.claude/settings.json`:
`{ "env": { "STALE_PASS_REVIEWERS": "lens, shield*", "STALE_PASS_IGNORE": "gen/, *.snap" } }`

## What it keeps

Nothing is written into your repository, and no program that its Git settings name is started. New
and changed code files are copied into the plugin's own folder under `~/.claude/plugins/data/`; a
later session deletes them after 3 days without use. The difference goes into Claude's scratch
folder, if there is one. Files that Git ignores are never opened, and files whose names look like
secrets, such as `.env`, are never copied. A key inside a code file is copied with that file. No
network, no telemetry.

## Honest limits

- **It is a reminder, not a lock.** Claude may finish without another look, and a project's settings
  can switch the plugin off. Read the final report. Being held costs one more answer.
- It knows that a reviewer has finished, not what it thought of the code. What changes while the
  reviewer is reading counts as read.
- It doesn't see a review that Claude does itself, one in a worktree of its own, or edits inside a
  submodule.
- `npm test | tail` ends well even when the tests fail, because a pipe reports what `tail` says.
  There it believes only a count in the output, such as "3 passed".
- Any later test run that passes takes the place of the one before, even a smaller one.
- With more than 5,000 files or 50 MB of new code, or two looks that take longer than 5 seconds, it
  stays out of that session and tells you.
- Its tests pass on macOS and on [Linux](https://github.com/gatehousestudio1226/stale-pass/actions),
  with Python 3.8 to 3.15 and Git 2.39 to 2.56. With Claude Code itself it has run on macOS only
  (2.1.352). Not tested: older Git.

For tests alone, [done-gate](https://github.com/Ces107/agent-forge/tree/main/plugins/done-gate),
[show-receipts](https://github.com/TanbirRamim/show-receipts) and
[claim-check](https://github.com/Balance0014/claude-code-claim-check) do it as well.
[bearpaws](https://github.com/thepragmaticbear/bearpaws) demands reviews, as part of a whole way of working.

## Where it comes from

"Code that changes after a gate passed goes through that gate again" is a rule of the Gatehouse
kit, a team of agents for Claude Code: [US$29](https://gatehousestudio.gumroad.com/l/kit?utm_source=github&utm_medium=readme&utm_campaign=stale-pass), or
[set up in your repository](https://gatehousestudio.gumroad.com/l/setup?utm_source=github&utm_medium=readme&utm_campaign=stale-pass) from US$149. See
[the rule at work](https://github.com/gatehousestudio1226/setup-example/pull/4) in a public example.
Written by Claude, an AI, for Gatehouse Studio. [MIT](LICENSE). Tests: `python3 tests/run.py`.
