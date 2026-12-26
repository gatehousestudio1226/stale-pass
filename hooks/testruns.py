"""Which shell commands run tests, and whether those tests passed.

A hook learns only whether the whole command line ended well. `npm test | tail`
ends well even when the tests fail, because a pipe reports what `tail` says. So
a run counts as passed only when the line can't hide a failure, or when the
output shows the count.
"""
import os
import re

MAX_LINE = 20000
TOKEN = re.compile(r"""
    (?P<space>[ \t\r]+ | \\\n | (?:(?<=\s)|^)\#[^\n]*)
  | (?P<redirect>\d*(?:&>>?|>>?[|&]?|<&?)[ \t]*(?:"[^"]*"|'[^']*'|[^\s;&|()<>]*))
  | (?P<operator>&&|\|[|&]?|;;?|&|\n|[()])
  | (?P<word>(?:"(?:[^"\\]|\\.)*(?:"|$)|'[^']*(?:'|$)|\\.|[^\s;&|()<>"'\\])+)
  | (?P<other>.)
""", re.VERBOSE | re.DOTALL)
QUOTES = re.compile(r"\\(.)|[\"']", re.DOTALL)
ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")

# Programs that do nothing but run tests.
RUNNERS = set("""pytest py.test vitest jest mocha jasmine karma rspec phpunit pest bats ctest tox nox nose2
    gotestsum cargo-nextest testcafe behave cucumber busted""".split())
# Programs whose first word says what to do: `go test`, `cargo +nightly test`.
FIRST = set("go cargo dotnet swift mix rails flutter dart zig stack cabal lein bazel bazelisk pants playwright cypress".split())
# Programs that take the word anywhere: `gradle clean test`, `make -C app test`.
ANYWHERE = set("""make gmake just task gradle gradlew mvn mvnw sbt rake turbo nx lerna moon composer artisan
    xcodebuild deno ember ng""".split())
ALSO = {"make": "check", "gmake": "check", "gradle": "check", "gradlew": "check", "mvn": "verify", "mvnw": "verify"}
PACKAGES = set("npm pnpm yarn bun".split())
# Work on packages and containers, not with them: `npm install jest`, `uv add pytest`, `docker pull x/pytest`.
UPKEEP = set("""install i ci add remove rm uninstall un update up upgrade view info show why ls list tree outdated publish pack
    link unlink init create config audit dedupe prune cache pkg explain search patch build pip sync lock use pull push tag logs
    inspect start stop kill""".split())
# Programs that start another program, named in one of their next words.
STARTERS = set("""npx bunx pnpx uv uvx poetry pipenv pdm rye hatch bundle coverage time timeout env nice nohup sudo exec
    caffeinate stdbuf cross-env dotenv dotenvx direnv doppler mise asdf nix devbox conda xvfb-run
    docker docker-compose podman kubectl""".split())
SCRIPTS = re.compile(r"^(?:python[\d.]*|pypy[\d.]*|node|ruby|php|perl|bash|sh|zsh|tsx|ts-node)$")
TEST_WORD = re.compile(r"^(?:tests?|specs?|e2e|nextest)(?:[:._-].*)?$|^.*[:._-](?:tests?|specs?|e2e)$")
TEST_SCRIPT = re.compile(r"(?:^|/)(?:tests?|specs?|e2e)/[^/]|(?:^|[/._-])(?:tests?|specs?|e2e)(?:[._-][^/]*)?$")
# With one of these no test runs, or the run never ends.
NO_RUN = re.compile(r"^(?:-h|--help|--version|--watch(?:All)?|--list|--listTests|--collect-only|--co|--no-run|--dry-run|--init|--ui)$"
                    r"|[:-]watch$")

FAILED = re.compile(r"""
    \b[1-9]\d*[ ](?:tests?[ ])?(?i:failed|failing|failures?|errors?|fail)\b
  | \b(?i:fail(?:ed|ures?|ing)?|errors?)\b[ ]{0,20}[:=]?[ ]{0,20}[1-9]\d*\b
  | ^[ \t]*(?:FAIL|FAILED|FAILURES!|not[ ]ok|---[ ]FAIL)\b | (?i:tests?[ ]failed|build[ ]failed|command[ ]failed|npm[ ]err)
  | ^Traceback
""", re.VERBOSE | re.MULTILINE)
PASSED = re.compile(r"""
    \b[1-9]\d*[ ](?:tests?[ ])?(?:passed|passing|pass)\b | \b(?i:pass(?:ed|ing)?)\b[ ]{0,20}[:=]?[ ]{0,20}[1-9]\d*\b
  | \b0[ ]failures\b | \bFAILURES:[ ]0\b | \bFailures:[ ]0,[ ]Errors:[ ]0\b | \b100%[ ]tests[ ]passed\b
  | ^ok[ ]+\t | \btest[ ]result:[ ]ok\b | ^OK\b | \bBUILD[ ]SUCCESS
""", re.VERBOSE | re.MULTILINE)


def split(line):
    """A command line as [words, operator, words, ...], without redirections and comments. A heredoc ends it."""
    items, words = [], []
    for match in TOKEN.finditer(line.split("<<", 1)[0][:MAX_LINE]):
        if match.lastgroup == "word":
            words.append(QUOTES.sub(lambda quote: quote.group(1) or "", match.group()))
        elif match.lastgroup == "operator":
            items += [words, match.group()] if words else [match.group()]
            words = []
    return items + ([words] if words else [])


def is_own(words, own):
    """Whether these words begin with one of the user's own test commands."""
    return any(words[:len(one)] == one for one in own)


def test_part(words, own=(), started=False):
    """The words from the test program on, or None when this command runs no tests."""
    while words and ASSIGNMENT.match(words[0]):  # it may hold a secret, so it is never kept
        words = words[1:]
    if not words or not started and any(NO_RUN.search(word) for word in words):
        return None
    if is_own(words, own):
        return words
    program = words[0].rsplit("/", 1)[-1]
    plain = [word for word in words[1:] if not word.startswith(("-", "+"))]
    first = plain[0] if plain else ""
    found = False
    if program in RUNNERS:
        found = first not in UPKEEP
    elif program in FIRST:
        found = bool(TEST_WORD.match(first)) or [program, first] == ["cypress", "run"]
    elif program in ANYWHERE:
        found = any(TEST_WORD.match(word) or word == ALSO.get(program) for word in plain)
    elif program in PACKAGES:
        scripts = plain[plain.index("run") + 1:][:1] if "run" in plain else plain
        found = first not in UPKEEP and (first in ("t", "tst") or any(TEST_WORD.match(word) or word in RUNNERS for word in scripts))
    elif SCRIPTS.match(program):
        if "-m" in words[:-1]:
            found = words[words.index("-m") + 1] in ("pytest", "unittest", "nose2", "tox")
        elif first.rsplit("/", 1)[-1] in ("manage.py", "artisan"):
            found = "test" in plain
        else:
            found = "--test" in words or not {"-c", "-e", "-p", "--eval"} & set(words) and bool(TEST_SCRIPT.search(first))
    elif program in STARTERS:
        for place in range(1, len(words)):
            if words[place] in UPKEEP:
                return None
            # An assignment or a second starter only stands in front of words that this loop comes to next.
            if ASSIGNMENT.match(words[place]) or words[place].rsplit("/", 1)[-1] in STARTERS and not is_own(words[place:], own):
                continue
            part = test_part(words[place:], own, started=True)
            if part:
                return part
    elif "/" in words[0] and not started:  # ./run-tests.sh
        found = bool(TEST_SCRIPT.search(words[0]))
    return words if found else None


def hides_failure(items, place):
    """Whether the line can end well although the command at this place failed."""
    if place > 1 and items[place - 1] == "(" and isinstance(items[place - 2], list) and items[place - 2][-1].endswith("$"):
        return True  # x=$(npm test)
    rest = items[place + 1:]
    while rest and rest[-1] in (";", "\n", ")"):
        rest = rest[:-1]
    fine = {"&&", "(", ")"}
    if any(isinstance(part, list) and part[0] == "set" and "pipefail" in part for part in items[:place]):
        fine.add("|")
    return any(isinstance(part, str) and part not in fine for part in rest)


def shows_result(items, place):
    """Whether the count would reach us: after the tests the line only cuts, copies, or searches for failures too."""
    rest = items[place + 1:]
    if not rest or rest[0] not in ("|", "|&"):
        return "&" not in rest
    return all(part in ("|", "|&") if isinstance(part, str)
               else part[0] in ("tail", "tee", "cat") or part[0] in ("grep", "egrep", "rg") and "fail" in " ".join(part).lower()
               for part in rest)


def look(payload, own=()):
    """(name, folder, passed) of the test run in a Bash call, or None when it has none.

    `own` holds the user's own test commands, each as a list of words.
    """
    given = payload.get("tool_input") or {}
    items = split(str(given.get("command") or ""))
    runs = [(place, test_part(item, own)) for place, item in enumerate(items) if isinstance(item, list)]
    runs = [(place, part) for place, part in runs if part]
    if not runs:
        return None
    folder = payload.get("cwd") or os.getcwd()
    for item in items[:runs[0][0]]:
        if isinstance(item, list) and item[0] == "cd" and len(item) == 2:
            inside = os.path.join(folder, os.path.expanduser(item[1]))
            folder = inside if os.path.isdir(inside) else folder
    answer = payload.get("tool_response")
    answer = answer if isinstance(answer, dict) else {"stdout": answer}
    output = "\n".join(str(answer.get(part) or "") for part in ("stdout", "stderr"))
    # A run without a word of output has most likely been moved to the background.
    ended = payload.get("hook_event_name") == "PostToolUse" and output.strip() and not (
        given.get("run_in_background") or answer.get("backgroundTaskId") or answer.get("interrupted"))
    shown = PASSED.search(output) and not FAILED.search(output)
    passed = bool(ended) and all(not hides_failure(items, place) or shown and shows_result(items, place) for place, _ in runs)
    return " && ".join(" ".join(part) for _, part in runs), folder, passed
