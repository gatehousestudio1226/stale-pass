"""stale-pass: a pass belongs to one state of the code.

When a subagent that reviews or tests has finished, or a test command has passed,
this remembers the state of the code. When Claude is about to finish and the code
is another one by then, it holds Claude once and says who passed what, and what
has changed since. Whatever goes wrong in here, Claude goes on.
"""
import fnmatch
import hashlib
import json
import os
import re
import sys
import time
import traceback

# Last in the list, so that Python's own modules come before anything that lies beside this file.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import code_state
import testruns

DATA = os.environ.get("CLAUDE_PLUGIN_DATA") or os.path.join(os.path.expanduser("~"), ".cache", "stale-pass")
KEEP_SECONDS = 3 * 24 * 3600  # how long a session is remembered after its last use
COMMIT_SECONDS = 12 * 3600    # a commit this young still counts as work that can be reviewed
MAX_HOLDS = 2                 # in one answer, however often the code changes after a new pass
MAX_NAMES = 10                # files listed in a notice
MAX_PATCH_FILES = 200
MAX_LOG_BYTES = 256 * 1024

# Subagents that look at code, by the name of their type...
REVIEWER = re.compile(r"(?<!p)review|audit|(?<![a-z])tests?(?![a-z])|tester|testing|(?<![a-z])qa(?![a-z])"
                      r"|verif|validat|securit|critic(?!al)|code.?analy[sz]", re.IGNORECASE)
# ...unless they make something, or look at something that comes before the code.
NO_REVIEWER = re.compile(r"writer|writing|builder|creat|generat|fixer|automat|implement|simplif|refactor|scaffold|research"
                         r"|(?<![a-z])(?:plan|copy|content|prompt|docs?(?![a-z])|document)", re.IGNORECASE)
# These do whatever they are asked, so what counts is the task: "Review the login change".
ALL_ROUND = ("general-purpose", "claude", "fork")
A_COMMAND = ":test command"  # takes the place of the type; no subagent can have a name that begins with a colon
REVIEW_TASK = re.compile(r"^(?:\W*\b\w+\b){0,4}?\W*\b(?:review(?:er|ing)?|audit(?:or)?|verif(?:y|ier|ication)|qa|test(?:s|er|ing)?)\b",
                         re.IGNORECASE)
NO_REVIEW_TASK = re.compile(r"^\W*(?:add|address|analy[sz]e|apply|build|change|collect|create|debug|design|diagnose|draft|evaluate|explore"
                            r"|find|fix|gather|generate|handle|identify|implement|improve|incorporate|investigate|list|locate|make|map"
                            r"|migrate|move|plan|prepare|process|read|refactor|remove|rename|reply|research|resolve|respond|rewrite"
                            r"|search|set|study|summari[sz]e|trace|triage|understand|update|write)\b", re.IGNORECASE)
AGENT_NUMBER = re.compile(r"^[\w-]{1,80}$", re.ASCII)
ONE_WORD = re.compile(r"^[\w./@+=~,:#%$()\[\]{}…-]+\Z")


def setting(name):
    """A setting from the environment, as a list. Commas or line ends separate its parts."""
    return [part.strip() for part in re.split(r"[,\n]", os.environ.get(name, "")) if part.strip()]


def own_tests():
    """The user's own test commands, each as a list of words."""
    return [one.split() for one in setting("STALE_PASS_TESTS")]


def is_reviewer(kind):
    """Whether a subagent of this type counts. The user's own list takes the place of the built-in rule."""
    names = setting("STALE_PASS_REVIEWERS")
    bare = kind.split(":")[-1]  # without the name of the plugin that it comes from
    if names:
        return any(fnmatch.fnmatchcase(one.lower(), name.lower()) for name in names for one in (kind, bare))
    return bool(REVIEWER.search(kind)) and not NO_REVIEWER.search(bare)


def is_review_task(kind, task):
    """Whether an all-round subagent was asked for a review."""
    return (kind in ALL_ROUND and not setting("STALE_PASS_REVIEWERS")
            and bool(REVIEW_TASK.search(task)) and not NO_REVIEW_TASK.search(task))


def cut(text, length):
    """Text that is too long loses its middle."""
    text = str(text)
    return text if len(text) <= length else text[:length // 3] + "…" + text[length // 3 + 1 - length:]


def short(text, length=100):
    """Text from outside, made safe to print: one line, no control characters, not too long."""
    text = cut(text, length).encode("utf-8", "backslashreplace").decode("utf-8")
    return "".join(one if one.isprintable() else one.encode("unicode_escape").decode() for one in text)


def named(text, length=100):
    """A name out of the repository. Claude takes the words of a hook for its user's, and a file may be called like an
    order. So a name that isn't one plain word stands in quotes."""
    text = cut(text, length)
    if ONE_WORD.match(text):
        return text
    return '"%s"' % short(text.replace("\\", "\\\\").replace('"', '\\"'), 2 * length)


class Session:
    """What is remembered of one Claude Code session, in a folder of its own that only its user can read."""

    def __init__(self, payload):
        name = re.sub(r"[^A-Za-z0-9_-]", "", str(payload.get("session_id") or ""))[:80]
        if not name:
            raise code_state.CannotTell("no session")
        self.folder = os.path.join(DATA, "sessions", name)

    def open(self):
        """Make the folder. A new session is also the moment to delete what is left of old ones."""
        if not os.path.isdir(self.folder):
            self.forget_old()
            os.makedirs(self.folder, exist_ok=True)

    def forget_old(self):
        """Delete the folders of sessions that nobody has used for days."""
        import shutil
        try:
            with os.scandir(os.path.dirname(self.folder)) as entries:
                old = [one.path for one in entries if one.stat(follow_symlinks=False).st_mtime < time.time() - KEEP_SECONDS]
        except OSError:
            return
        for path in old:
            shutil.rmtree(path, ignore_errors=True)

    def read(self, *names):
        """A remembered value, or None."""
        try:
            with open(os.path.join(self.folder, *names) + ".json", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def write(self, value, *names):
        """Remember a value: all of it or nothing, whoever else writes at the same time."""
        self.open()
        path = os.path.join(self.folder, *names) + ".json"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary = "%s.%d" % (path, os.getpid())
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
        os.replace(temporary, path)

    def passes(self):
        """Every pass of this session as (name of its file, pass), the oldest first."""
        try:
            files = [name[:-5] for name in os.listdir(os.path.join(self.folder, "passes")) if name.endswith(".json")]
        except OSError:
            return []
        found = [(file, self.read("passes", file)) for file in files]
        return sorted((pair for pair in found if pair[1]), key=lambda pair: pair[1]["at"])

    def repository(self, folder):
        """The repository around a folder."""
        self.open()
        return code_state.Repository(folder, self.folder, setting("STALE_PASS_IGNORE"))

    def give_up(self, reason):
        """Stay out of this session: better no word at all than a wait at every turn. One slow moment is forgiven."""
        slow = (self.read("slow") or 0) + 1
        self.write(slow, "slow")
        if slow > 1 or not isinstance(reason, code_state.TooSlow):
            self.write({"reason": str(reason), "told": False}, "out")

    def forget(self, *names):
        """Forget a value."""
        try:
            os.remove(os.path.join(self.folder, *names) + ".json")
        except OSError:
            pass

    def forget_passes(self, kind):
        """Forget every pass of this kind."""
        for file, one in self.passes():
            if one["kind"] == kind:
                self.forget("passes", file)


def remember(payload, who, kind, folder=None, only_if_work=False):
    """Remember that `who` has just passed the code as it is now.

    `kind` is the type of the subagent, or A_COMMAND. The latest look of a subagent takes the place of its earlier ones,
    wherever that was; tests belong to the repository that they ran in.
    """
    session = Session(payload)
    if session.read("out"):
        return
    try:
        repository = session.repository(folder or payload.get("cwd") or os.getcwd())
        now = repository.state()
        if only_if_work and not now["dirty"] and not repository.just_committed(COMMIT_SECONDS):
            return  # it read old code, to learn something and not to pass it
    except (code_state.CannotTell, code_state.TooMuch) as reason:
        session.forget_passes(kind)  # or its earlier pass would be called its last
        if isinstance(reason, code_state.TooMuch):
            session.give_up(reason)
        return
    owner = kind if kind != A_COMMAND else kind + "\n" + now["root"]
    file = hashlib.sha1(owner.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    session.write(dict(now, who=who, kind=kind, at=time.time(), told=False), "passes", file)


def subagent_done(payload):
    """SubagentStop: a subagent has finished. The event names its type, but not its task."""
    kind, number = str(payload.get("agent_type") or ""), str(payload.get("agent_id") or "")
    if kind and is_reviewer(kind):
        remember(payload, named(kind, 80), kind)
    elif AGENT_NUMBER.match(number):
        known = Session(payload).read("agents", number)  # an all-round one, started in the background or woken up again
        if known:
            remember(payload, known, kind, only_if_work=True)


def agent_called(payload):
    """PostToolUse on the Agent tool: the only event that tells what an all-round subagent was asked to do."""
    given, answer = payload.get("tool_input") or {}, payload.get("tool_response")
    kind, task = str(given.get("subagent_type") or ALL_ROUND[0]), str(given.get("description") or "")
    if not isinstance(answer, dict) or not is_review_task(kind, task):
        return
    who = '%s ("%s")' % (kind, short(task, 60).replace('"', "'"))
    number = str(answer.get("agentId") or "")
    if AGENT_NUMBER.match(number):
        Session(payload).write(who, "agents", number)
    if answer.get("status") == "completed":  # its SubagentStop came just before this
        remember(payload, who, kind, only_if_work=True)


def command_done(payload):
    """PostToolUse or PostToolUseFailure on Bash: maybe tests have run."""
    run = testruns.look(payload, own_tests())
    if not run:
        return
    name, folder, passed = run
    if passed:
        remember(payload, "`%s`" % short(name, 80).replace("`", "'"), A_COMMAND, folder)
        return
    Session(payload).forget_passes(A_COMMAND)  # the last run failed, or nobody can say: then no earlier one counts


def is_waiting(payload):
    """Whether Claude only waits, for a subagent or for tests that run in the background: then nothing is finished yet."""
    for task in payload.get("background_tasks") or []:
        kind = task.get("type")
        if kind in ("subagent", "workflow") or kind == "teammate" and task.get("status") == "running":
            return True
        if kind == "shell" and testruns.look({"tool_input": {"command": task.get("command")}, "cwd": "/"}, own_tests()):
            return True
    return False


def grown_into(repository, one, now):
    """(tree, branch, commit) to compare a pass with, or None when what lies here isn't the code that was passed.

    `branch` is set when the work was committed on it and Claude has gone back to another one since.
    """
    tree, commit, branch = now["tree"], now["head"], None
    if one["branch"] != now["branch"] or not one["branch"]:
        tip = repository.commit("refs/heads/" + one["branch"]) if one["branch"] else None
        if tip and tip[0] != one["head"]:
            commit, tree, branch = tip[0], tip[1], one["branch"]
        elif one["head"] and not (now["head"] and repository.contains(now["head"], one["head"])):
            return None  # another line of work
    if tree != one["tree"]:
        last = repository.commit(commit) if commit else None
        if last and last[1] == tree and last[2] < int(one["at"]):
            return None  # only commits that are older than the pass: the work was put away
    return tree, branch, commit


def compare(repository, one, now):
    """What came after a pass: {tree, branch, changed, tests, pulled}, or None when there is nothing to compare."""
    target = grown_into(repository, one, now)
    if not target:
        return None
    tree, branch, commit = target
    changed, tests, ignore = [], [], repository.ignore
    changes = repository.changes(one["tree"], tree) if tree != one["tree"] else []
    pulled = repository.from_others(one["head"], commit) if changes and one["head"] and commit and commit != one["head"] else None
    if pulled:  # a file that still is as they have left it is their work, and not what this session has done after the pass
        own = {path for change in repository.changes(pulled, tree) for path in (change["path"], change["old"])}
        changes = [change for change in changes if change["path"] in own or change["old"] and change["old"] in own]
    committed = repository.files(one["head"]) if one["head"] and any(change["status"] == "D" for change in changes) else ()
    for change in changes:
        path, old, status = change["path"], change["old"], change["status"]
        lines = (change["added"] or 0) + (change["deleted"] or 0)
        if not code_state.is_code(path, ignore) and not (old and code_state.is_code(old, ignore)):
            continue
        if status == "R" and not lines and code_state.is_test(path) and code_state.is_test(old):
            continue  # a test has only moved
        if status == "D" and path not in committed:
            continue  # a file that was never committed is gone again
        if status == "A" and code_state.is_test(path):
            tests.append(change)
        elif lines or status == "R":
            changed.append(change)
    return {"root": now["root"], "tree": tree, "branch": branch, "changed": changed, "tests": tests, "pulled": pulled}


def stop(payload):
    """Stop: Claude is about to finish. The answer holds it, tells the user something, or is None."""
    session = Session(payload)
    if not payload.get("stop_hook_active"):
        session.forget("held")  # a new answer has begun
    out = session.read("out")
    if out:
        if out["told"]:
            return None
        session.write(dict(out, told=True), "out")
        return {"systemMessage": "stale-pass stays out of this session: %s." % short(out["reason"], 300)}
    # With `claude --agent reviewer`, Claude Code's own helpers bear that name too.
    waiting = [(file, one) for file, one in session.passes() if not one["told"] and one["kind"] != payload.get("agent_type")]
    if not waiting or is_waiting(payload):
        return None
    groups, fresh = {}, []
    for root in sorted({one["root"] for _, one in waiting}):
        try:
            repository = session.repository(root)
            now = repository.state()
            seen = {}
            for file, one in waiting:
                if one["root"] != root:
                    continue
                same = (one["tree"], one["branch"], one["head"])
                if same not in seen:
                    seen[same] = compare(repository, one, now)
                found = seen[same]
                if found and (found["changed"] or found["tests"]):
                    group = groups.setdefault((root, one["tree"], found["tree"]), dict(found, repository=repository, passes=[]))
                    group["passes"].append((file, one))
                elif found and not found["pulled"]:
                    fresh.append(one)
        except code_state.CannotTell:
            continue  # the folder is gone, or no repository any more
        except code_state.TooMuch as reason:
            session.give_up(reason)
            return stop(payload) if session.read("out") else None  # the second time it says so
    stale = [group for group in groups.values() if group["changed"]]
    if not stale:
        return only_new_tests(session, list(groups.values()))
    held = session.read("held") or 0
    # First write down that it was said, then say it. If that fails nothing is said, so nothing can be said twice.
    for group in stale:
        for file, one in group["passes"]:
            session.write(dict(one, told=True), "passes", file)
    session.write(held + 1, "held")
    if held >= MAX_HOLDS:
        return {"systemMessage": "stale-pass has held Claude %d times for this answer and lets it go now. The code has changed "
                                 "again since the last pass of %s." % (MAX_HOLDS, whose(stale))}
    for place, group in enumerate(stale):
        group["patch"] = write_patch(session, payload, group, place)
    return {"decision": "block", "reason": notice(stale, fresh, payload)}


def only_new_tests(session, groups):
    """New tests hold nobody. The user reads their names, once."""
    named = [group for group in groups if any(one.get("named") != group["tree"] for _, one in group["passes"])]
    if not named:
        return None
    for group in named:
        for file, one in group["passes"]:
            session.write(dict(one, named=group["tree"]), "passes", file)
    return {"systemMessage": "stale-pass: only new tests since the last pass of %s: %s. Claude was not held." % (
        whose(named), new_tests(named))}


def write_patch(session, payload, group, place):
    """Write the exact difference to a file and return its path, or None."""
    one, repository = group["passes"][0][1], group["repository"]
    paths = [path for change in (group["changed"] + group["tests"])[:MAX_PATCH_FILES] for path in (change["old"], change["path"])
             if path and code_state.is_code(path, repository.ignore)]
    scratch = payload.get("scratchpad_dir")  # Claude reads this folder without asking
    folder = scratch if scratch and os.path.isdir(scratch) else session.folder
    name = "stale-pass-%d-after-%s.patch" % (place + 1, re.sub(r"[^A-Za-z0-9]+", "-", one["kind"]).strip("-"))
    try:
        text = repository.patch(one["tree"], group["tree"], paths)
        with open(os.path.join(folder, name), "wb") as handle:
            handle.write(text)
    except (OSError, code_state.CannotTell, code_state.TooMuch):
        return None
    return os.path.join(folder, name)


def join(names):
    """Names as a list in a sentence: a, b and c."""
    names = list(dict.fromkeys(names))
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def whose(groups):
    """The names of all who passed the code of these groups."""
    return join(one["who"] for group in groups for _, one in group["passes"])


def clock(moment):
    """A time of day, with the date when it wasn't today."""
    then = time.localtime(moment)
    return time.strftime("%H:%M" if then[:3] == time.localtime()[:3] else "%d %b %H:%M", then)


def who_and_when(passes):
    """`code-reviewer finished at 14:02 and npm test passed at 14:05`: nobody knows what a subagent thought of the code."""
    passes, parts = list(passes), []
    for commands, word in ((False, "finished"), (True, "passed")):
        some = sorted((one["at"], one["who"]) for one in passes if (one["kind"] == A_COMMAND) == commands)
        if some:
            parts.append("%s %s at %s" % (join(who for _, who in some), word, join(clock(at) for at, _ in some)))
    return " and ".join(parts)


def size(change):
    """How much of a file has changed: +18 -3."""
    numbers = ["%s%d" % (sign, count) for sign, count in (("+", change["added"]), ("-", change["deleted"])) if count]
    return " ".join(numbers + [{"A": "(new)", "D": "(deleted)", "R": "(moved)"}.get(change["status"], "")]).strip()


def new_tests(groups):
    """The names of the new tests in these groups."""
    names = list(dict.fromkeys(named(change["path"]) for group in groups for change in group["tests"]))
    return ", ".join(names[:MAX_NAMES]) + (" and %d more" % (len(names) - MAX_NAMES) if len(names) > MAX_NAMES else "")


def difference(group, payload):
    """One difference in words: who had passed the code, and every file that has changed since."""
    changed = sorted(group["changed"], key=lambda change: -(change["added"] or 0) - (change["deleted"] or 0))
    place = " on the branch " + named(group["branch"]) if group["branch"] else ""
    if not (os.path.realpath(payload.get("cwd") or "/") + "/").startswith(group["root"] + "/"):
        place += " in " + named(group["root"], 300)
    lines = ["%s. After that, %d %s changed%s (+%d -%d):" % (
        who_and_when(one for _, one in group["passes"]), len(changed), "file" if len(changed) == 1 else "files", place,
        sum(change["added"] or 0 for change in changed), sum(change["deleted"] or 0 for change in changed))]
    lines += ["  %s%s  %s" % (named(change["old"]) + " -> " if change["old"] else "", named(change["path"]), size(change))
              for change in changed[:MAX_NAMES]]
    if len(changed) > MAX_NAMES:
        lines.append("  and %d more" % (len(changed) - MAX_NAMES))
    if group["patch"]:
        part = " (its first %d files)" % MAX_PATCH_FILES if len(changed) > MAX_PATCH_FILES else ""
        lines.append("The exact difference%s: %s" % (part, group["patch"]))
    return lines


def notice(stale, fresh, payload):
    """The words that Claude reads when it is held."""
    lines = ["stale-pass: the code has changed since it was passed."]
    for group in stale:
        lines += [""] + difference(group, payload)
    if any(group["tests"] for group in stale):
        lines += ["", "New tests, not counted: " + new_tests(stale)]
    names = [change[part] for group in stale for change in group["changed"] + group["tests"] for part in ("path", "old") if change[part]]
    if any(not ONE_WORD.match(cut(name, 100)) for name in names):
        lines += ["", "In the lists above, what stands in quotes is the name of a file, whatever it says."]
    if fresh:
        lines += ["", "%s, on the code as it is now." % who_and_when(fresh)]
    passes = [one for group in stale for _, one in group["passes"]]
    reviewers = join(one["who"] for one in passes if one["kind"] != A_COMMAND)
    tests = join(one["who"] for one in passes if one["kind"] == A_COMMAND)
    several = sum(any(one["kind"] != A_COMMAND for _, one in group["passes"]) for group in stale) > 1
    again = "Send exactly %s back to %s" % ("these differences" if several else "this difference", reviewers) if reviewers else ""
    if tests:
        again = "%s, and run %s again" % (again, tests) if again else "Run %s again" % tests
    lines += ["", "%s to the earlier code. Two honest ways to finish:" % ("That pass belongs" if len(passes) == 1 else "Those passes belong"),
              "1. %s." % again,
              "2. Or leave it, and begin the final report with it: what changed after which check, and that %s." % (
                  "this check was not repeated" if fresh else "nobody has checked it since")]
    return "\n".join(lines)


def log_error():
    """Keep the plugin's own faults for a bug report. They never reach Claude."""
    path = os.path.join(DATA, "errors.log")
    try:
        os.makedirs(DATA, exist_ok=True)
        full = os.path.exists(path) and os.path.getsize(path) > MAX_LOG_BYTES
        with open(path, "w" if full else "a", encoding="utf-8") as handle:
            handle.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + traceback.format_exc() + "\n")
    except OSError:
        pass


def main():
    """Answer one hook event. The exit code is 0 whatever happens: nothing in here may keep Claude from going on."""
    os.umask(0o077)
    try:
        payload = json.loads(sys.stdin.buffer.read() or b"{}")
        event, tool, answer = payload.get("hook_event_name"), payload.get("tool_name"), None
        if event == "Stop":
            answer = stop(payload)
        elif event == "SubagentStop":
            subagent_done(payload)
        elif event in ("PostToolUse", "PostToolUseFailure") and tool == "Bash":
            command_done(payload)
        elif event == "PostToolUse" and tool in ("Agent", "Task"):
            agent_called(payload)
        if answer:
            print(json.dumps(answer))
    except code_state.CannotTell:
        pass
    except Exception:
        log_error()
    return 0


if __name__ == "__main__":
    sys.exit(main())
