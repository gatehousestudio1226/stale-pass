"""The state of the code as a real Git tree, kept outside the repository.

A copy of the index stands in for the real one, and Git writes new objects into
the plugin's own folder (GIT_OBJECT_DIRECTORY). So nothing in the repository
changes: no file, no staging area, no object. Files that Git ignores are never
opened. Files that look like secrets are never copied, even when Git doesn't
ignore them; one that is committed may be read by Git itself, to see whether it
has changed, as in every `git status`. Nothing here uses the network.
"""
import fnmatch
import os
import re
import subprocess
import time

# Past any of these the plugin stays out of the session, so that nobody has to wait for it.
SECONDS = 5.0
MAX_FILES = 5000
MAX_BYTES = 50 * 1024 * 1024
# A single file larger than this is data, not something that a reviewer reads.
MAX_FILE_BYTES = 1024 * 1024
MANY_FILES = 100

SETTINGS = (
    "--literal-pathspecs",             # a file may be called ":(top)x" or "*"
    "-c", "core.fsmonitor=false",      # a repository can name a program here
    "-c", "core.hooksPath=/dev/null",  # none of the repository's hooks runs; switch_programs_off() sees to those in its settings
    "-c", "safe.bareRepository=explicit",  # or a folder of a cloned project can pass for a repository with settings of its own
    "-c", "core.splitIndex=false",     # or Git writes beside the real index
    "-c", "core.fsync=none",           # these copies need not survive a power cut
    "-c", "core.safecrlf=false",
)

# New files that programs leave behind. Only files that Git doesn't know are looked up here.
LEFTOVERS = (
    "node_modules/", ".venv/", "venv/", "__pycache__/", "*.pyc", ".cache/", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/",
    ".tox/", ".nox/", ".next/", ".nuxt/", ".output/", ".svelte-kit/", ".angular/", ".vite/", ".turbo/", ".parcel-cache/",
    ".gradle/", ".terraform/", ".direnv/", ".vercel/", ".netlify/", ".wrangler/", ".expo/", "dist/",
    "coverage/", "htmlcov/", ".nyc_output/", ".coverage", ".coverage.*", "coverage.xml", "junit.xml", "test-results/",
    "playwright-report/", ".playwright-mcp/", "storybook-static/", ".astro/", ".serena/", ".eslintcache", ".stylelintcache",
    ".phpunit.result.cache", "coverage.out", "nohup.out", "*.pid",
    ".claude/worktrees/", ".claude/logs/", ".claude/cache/", ".claude/state/", ".claude/*.lock", ".claude/settings.local.json",
    ".idea/", ".history/", ".DS_Store", "*.log", "*.tmp", "*.swp", "*~",
)

SECRET_NAME = re.compile(r"""^(?:
    \.env | \.env[._~-].* | .*\.env | \.envrc | \.(?:dev|prod)\.vars(?:\..*)?
  | .*\.(?:pem|key|p8|p12|pfx|ppk|jks|keystore|keytab|kdbx|ovpn|gpg|asc|htpasswd|tfvars|tfstate) | .*\.(?:tfvars|tfstate)\..*
  | id_(?:rsa|dsa|ecdsa|ed25519)(?!.*\.pub$).*
  | [._]netrc | \.(?:pgpass|my\.cnf|mylogin\.cnf|git-credentials|npmrc|pypirc|dockercfg|vault-token|boto|s3cfg|terraformrc|msmtprc)
  | credentials | (?:.*\.)?(?:kubeconfig|token) | kubeconfig\.ya?ml | rclone\.conf | auth\.json | token\.(?:json|pickle)
  | \.?(?:secrets?|passw(?:or)?ds?|htpasswd|vault[._-]?pass(?:word)?
        |(?:private|secret|api|access|deploy|ssh)[._-]?keys?|(?:secret|access|auth|api|github)[._-]?tokens?)
  | (?:key|keystore|signing|release)\.properties
  | (?:(?:.*[._-])?(?:private|api|access|deploy|gcp|firebase)[._-]?keys?|passw(?:or)?ds?|(?:access|refresh|auth)[._-]?tokens?
      |.*(?:credential|secret|service[-_]?account|adminsdk).*)\.(?:json|ya?ml|toml|ini|cfg|conf|properties|xml|csv|txt)
)$""", re.IGNORECASE | re.VERBOSE)
SECRET_FOLDER = re.compile(r"(?:^|/)(?:\.(?:ssh|gnupg|aws|kube|docker|auth)/|\.?secrets?/[^/.]+$)")
EXAMPLE = re.compile(r"(?:[._-](?:example|sample|template)|\.(?:dist|defaults?|schema))(?:\.(?!local$)\w+)?$", re.IGNORECASE)

DOCUMENTS = set("md markdown mdown mdx rst adoc asciidoc txt text org tex rtf pdf doc docx odt ppt pptx xls xlsx csv tsv jsonl ndjson".split())
DOCUMENT_NAMES = set("license licence copying notice authors contributors changelog changes readme todo".split())
# Plain text that is part of the program all the same.
NO_DOCUMENT = re.compile(r"(?:^|/)(?:[^/]*(?:requirements|constraints)[^/]*|requirements/[^/]*|CMakeLists|robots)\.txt$")
BINARIES = set("""
    png jpg jpeg gif webp avif ico icns bmp tif tiff heic svg psd ai eps sketch fig
    mp3 wav ogg flac m4a mp4 mov webm avi mkv woff woff2 ttf otf eot
    zip gz tgz bz2 xz zst 7z rar tar jar war whl so dylib dll exe o a class pyc wasm bin dat
    db sqlite sqlite3 db-journal db-wal db-shm parquet pkl npy npz onnx pt bak orig rej tsbuildinfo
""".split())
WRITTEN_BY_TOOLS = ("next-env.d.ts",)

TEST_PATH = re.compile(r"""
    (?:^|/)(?i:tests?|__tests__|specs?|e2e|cypress|fixtures|testdata|__snapshots__|__mocks__)/
  | (?:^|/)(?:test_[^/]* | [^/]*[._-](?:tests?|spec|e2e|cy)\.[^/]+ | conftest\.py
             | [^/]*(?:Tests?|Spec)\.(?:java|kts?|scala|groovy|cs|swift|php|mm?))$
""", re.VERBOSE)


class CannotTell(Exception):
    """There is nothing to compare here: no repository, no Git, or no right to read it."""


class TooMuch(Exception):
    """Too much in this repository is new to be compared at every turn."""


class TooSlow(TooMuch):
    """Comparing this repository took too long, this time."""


def is_secret(path):
    """Whether a file looks like one that holds secrets, by its name or its folder."""
    name = path.rsplit("/", 1)[-1]
    return bool(SECRET_FOLDER.search(path) or SECRET_NAME.match(name) and not EXAMPLE.search(name))


def is_test(path):
    """Whether a file belongs to the tests, by its name or its folder."""
    return bool(TEST_PATH.search(path))


def is_meant(path, pattern):
    """Whether one of the user's patterns means this path: a file or a folder, anywhere, stars allowed."""
    folder = pattern.rstrip("/") + "/*"
    return any(fnmatch.fnmatchcase(path, one) for one in (pattern, folder, "*/" + pattern, "*/" + folder))


def is_code(path, ignore=()):
    """Whether a change to this file matters: no secret, no document, no picture or other binary."""
    name = path.rsplit("/", 1)[-1]
    if is_secret(path) or name in WRITTEN_BY_TOOLS or any(is_meant(path, pattern) for pattern in ignore):
        return False
    stem, _, extension = name.lower().rpartition(".")
    if not stem:
        return extension not in DOCUMENT_NAMES  # README, Makefile, .gitignore
    if extension in DOCUMENTS:
        return bool(NO_DOCUMENT.search(path))
    return extension not in BINARIES


def quoted(folder):
    """A folder as an entry of GIT_ALTERNATE_OBJECT_DIRECTORIES, a list that is separated by colons."""
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def listed(paths):
    """Paths in the form in which Git reads them from its input."""
    return b"".join(os.fsencode(path) + b"\0" for path in paths)


class Repository:
    """The working tree that `folder` lies in. `store` is a folder of the plugin, `ignore` the user's own patterns."""

    def __init__(self, folder, store, ignore=()):
        self.deadline = time.monotonic() + SECONDS
        self.root, self.store, self.ignore, self.settings = folder, store, tuple(ignore), list(SETTINGS)
        self.environment = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C",
                                GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="none")
        for name in ("GIT_GLOB_PATHSPECS", "GIT_NOGLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"):
            self.environment.pop(name, None)
        answer = self.git("rev-parse", "--show-toplevel", "--git-path", "index", "--git-path", "objects")
        lines = os.fsdecode(answer).split("\n")
        if len(lines) != 4 or not os.path.isabs(lines[0]):
            raise CannotTell("no working tree, or a line end in its name")
        self.root, self.index = lines[0], os.path.join(folder, lines[1])
        others = self.environment.get("GIT_ALTERNATE_OBJECT_DIRECTORIES")
        self.environment["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = ":".join(
            [quoted(os.path.realpath(os.path.join(folder, lines[2])))] + ([others] if others else []))
        self.environment["GIT_OBJECT_DIRECTORY"] = os.path.join(store, "objects")
        os.makedirs(self.environment["GIT_OBJECT_DIRECTORY"], exist_ok=True)  # without it Git sees no repository
        self.switch_programs_off()

    def switch_programs_off(self):
        """Settings can name programs: filters such as Git LFS and git-crypt, which Git would start only to see whether a
        file has changed, and since Git 2.54 hooks too, which core.hooksPath doesn't stop."""
        found = os.fsdecode(self.git("config", "--null", "--name-only", "--get-regexp",
                                     r"^(filter\..*\.(clean|process)|hook\..*\.(command|event))$", accept=(0, 1)))
        for name in {key.rpartition(".")[0] for key in found.split("\0") if key}:
            if "=" in name:
                raise CannotTell("a program that can't be switched off")
            for off in (".enabled=false",) if name.startswith("hook.") else (".clean=", ".process=", ".required=false"):
                self.settings += ["-c", name + off]

    def run(self, *arguments, data=None, index=None, accept=(0,)):
        """Run Git in the working tree. CannotTell when it fails, TooSlow when it isn't done in time."""
        source = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
        too_slow = TooSlow("comparing %s takes longer than %d seconds" % (self.root, SECONDS))
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise too_slow
        try:
            done = subprocess.run(["git", "-C", self.root, *self.settings, *arguments],
                                  env=dict(self.environment, GIT_INDEX_FILE=index) if index else self.environment,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=left, **source)
        except subprocess.TimeoutExpired:
            raise too_slow
        except OSError as error:
            raise CannotTell(str(error))
        if done.returncode not in accept:
            raise CannotTell(os.fsdecode(done.stderr)[:300])
        return done

    def git(self, *arguments, **options):
        """What Git prints."""
        return self.run(*arguments, **options).stdout

    def version(self):
        """The version of Git: (2, 54)."""
        found = re.search(rb"(\d+)\.(\d+)", self.git("version"))
        return (int(found.group(1)), int(found.group(2))) if found else (0, 0)

    def state(self):
        """The working tree as it is now: {root, branch, head, tree, dirty}."""
        index = os.path.join(self.store, "index-%d" % os.getpid())
        try:
            self.copy_index(index)
            branch, head, staged, changed = self.known_files(index)
            new = [path for path in self.new_files(index) if is_code(path, self.ignore)]
            paths = self.unfiltered(self.readable(changed + new))
            if paths:
                # With this setting Git writes one pack for all of them, ten times as fast as a file for each.
                # Before 2.37 it writes a pack for each, which is slower than anything else.
                one_pack = ("-c", "core.bigFileThreshold=1") if len(paths) > MANY_FILES and self.version() >= (2, 37) else ()
                self.git(*one_pack, "update-index", "-z", "--add", "--remove", "--replace", "--stdin", index=index, data=listed(paths))
            tree = self.git("write-tree", "--missing-ok", index=index).decode().strip()
        finally:
            for leftover in (index, index + ".lock"):
                if os.path.exists(leftover):
                    os.remove(leftover)
        dirty = bool(new) or any(is_code(path, self.ignore) for path in staged + changed)
        return {"root": self.root, "branch": branch, "head": head, "tree": tree, "dirty": dirty}

    def copy_index(self, copy):
        """Copy the index together with its time, which Git compares with the times of the files."""
        try:
            with open(self.index, "rb") as source:
                content, facts = source.read(), os.fstat(source.fileno())
        except FileNotFoundError:
            return  # nothing was ever staged here
        except OSError as error:
            raise CannotTell(str(error))
        with open(copy, "wb") as target:
            target.write(content)
        os.utime(copy, ns=(facts.st_atime_ns, facts.st_mtime_ns))

    def known_files(self, index):
        """(branch, commit, staged paths, paths changed since) of the files that Git knows."""
        branch = head = None
        staged, changed = [], []
        entries = self.git("status", "--porcelain=v2", "--branch", "--no-ahead-behind", "-z", "--untracked-files=no", "--no-renames",
                           "--ignore-submodules=dirty", index=index)
        for entry in os.fsdecode(entries).split("\0"):
            if entry.startswith("# branch.oid ") and entry != "# branch.oid (initial)":
                head = entry[13:]
            elif entry.startswith("# branch.head ") and entry != "# branch.head (detached)":
                branch = entry[14:]
            elif entry.startswith("1 "):
                fields = entry.split(" ", 8)
                if fields[1][0] != ".":
                    staged.append(fields[8])
                if fields[1][1] != ".":
                    changed.append(fields[8])
            elif entry.startswith("u "):  # a merge that isn't resolved yet
                changed.append(entry.split(" ", 10)[10])
        return branch, head, staged, changed

    def new_files(self, index):
        """The files that Git neither knows nor ignores. A repository inside this one ends with a slash and is left out."""
        leftovers = [part for pattern in LEFTOVERS for part in ("-x", pattern)]
        found = self.git("ls-files", "-z", "--others", "--exclude-standard", *leftovers, index=index)
        return [path for path in os.fsdecode(found).split("\0") if path and not path.endswith("/")]

    def readable(self, paths):
        """Those of the paths that may be copied: code, and not too large. A file that is gone stays in the list."""
        chosen, total = [], 0
        for path in paths:
            if not is_code(path, self.ignore):
                continue
            full = os.path.join(self.root, path)
            try:
                facts = os.lstat(full)
            except OSError:
                chosen.append(path)
                continue
            kind = facts.st_mode & 0o170000
            if kind == 0o100000 and facts.st_size <= MAX_FILE_BYTES and os.access(full, os.R_OK):
                chosen.append(path)
                total += facts.st_size
            elif kind in (0o120000, 0o040000):  # a link, of which Git keeps the target's name only, or a submodule
                chosen.append(path)
        if len(chosen) > MAX_FILES or total > MAX_BYTES:
            raise TooMuch("%d files (%d MB) are new or changed in %s" % (len(chosen), total // 1024 // 1024, self.root))
        return chosen

    def unfiltered(self, paths):
        """The paths without those that belong to a filter: what git-crypt keeps secret lies open in the working tree."""
        if not paths:
            return []
        answer = self.git("check-attr", "-z", "--stdin", "filter", data=listed(paths)).split(b"\0")
        filters = dict(zip(answer[0::3], answer[2::3]))
        return [path for path in paths if filters.get(os.fsencode(path), b"unspecified") in (b"unspecified", b"unset")]

    def commit(self, name):
        """(id, tree, time) of a commit, or None when there is none by that name."""
        found = self.git("log", "-1", "--no-show-signature", "--format=%H %T %ct", name, "--", accept=(0, 128)).split()
        return (found[0].decode(), found[1].decode(), int(found[2])) if len(found) == 3 else None

    def contains(self, newer, older):
        """Whether the history of one commit contains the other."""
        return self.run("merge-base", "--is-ancestor", older, newer, accept=(0, 1, 128)).returncode == 0

    def from_others(self, older, newer):
        """The newest commit after `older` that somebody else has made, as after `git pull`, or None."""
        me = re.search(rb"<([^<>]+)>", self.git("var", "GIT_COMMITTER_IDENT", accept=(0, 128)))
        commits = self.git("log", "-1000", "--no-show-signature", "--format=%H %ce", older + ".." + newer, "--", accept=(0, 128)) if me else b""
        for commit, _, committer in (line.partition(b" ") for line in commits.split(b"\n")):
            if committer and committer != me.group(1):
                return commit.decode()
        return None

    def files(self, commit):
        """The paths of all files in a commit."""
        return set(os.fsdecode(self.git("ls-tree", "-r", "-z", "--name-only", "--full-tree", commit)).split("\0"))

    def just_committed(self, seconds):
        """Whether the last thing that happened to this working tree's HEAD was a commit, not long ago."""
        last = self.git("log", "-g", "-1", "--no-show-signature", "--date=unix", "--format=%gd %gs", "HEAD", "--", accept=(0, 128))
        found = re.match(rb"HEAD@\{(\d+)\} commit", last)
        return bool(found) and time.time() - int(found.group(1)) < seconds

    def changes(self, before, after):
        """What differs between two trees: [{path, old, status, added, deleted}]. A binary file has no numbers."""
        tokens = os.fsdecode(self.git("diff-tree", "-r", "-M", "--raw", "--numstat", "-z", "--no-ext-diff", "--no-textconv",
                                      before, after)).split("\0")
        kinds, found, place = {}, [], 0
        while place < len(tokens) and tokens[place]:
            token = tokens[place]
            if token.startswith(":"):  # ":100644 100644 <old> <new> M", then one path, or two for a rename
                kind = token.rsplit(" ", 1)[1][0]
                place += 2 if kind == "R" else 1
                kinds[tokens[place]] = kind
            else:  # "18<tab>3<tab>path", or "18<tab>3<tab>" and then two paths
                added, deleted, path = token.split("\t", 2)
                old = None
                if not path:
                    old, path = tokens[place + 1], tokens[place + 2]
                    place += 2
                found.append({"path": path, "old": old, "status": kinds.get(path, "M"),
                              "added": None if added == "-" else int(added),
                              "deleted": None if deleted == "-" else int(deleted)})
            place += 1
        return found

    def patch(self, before, after, paths):
        """The difference between two trees as text, for these paths only."""
        return self.git("diff-tree", "-r", "-M", "-p", "--no-ext-diff", "--no-textconv", "--no-color",
                        before, after, "--", *paths)
