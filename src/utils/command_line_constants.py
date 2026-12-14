"""Shared constants for strict command-line validation."""

import os

# Exact @playwright/test pin — must match Dockerfile.executor's global install. Do not use ranges.
PLAYWRIGHT_TEST_PIN = "1.61.0"
# Clone-local LambdaTest Playwright wrapper; prefer this over global `npx`.
LOCAL_PLAYWRIGHT_NODE_SDK = "node_modules/.bin/playwright-node-sdk"

BLOCKED_PATHS = [
    "/etc",
    "/root",
    "/.ssh",
    "/.bash_history",
    "/.zsh_history",
    "/.git-credentials",
    "/.npmrc",
    "/.docker",
    "/.aws",
    "/.gcloud",
    "known_hosts",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "authorized_keys",
    "/.env",
    "/proc",
    "/sys",
    "/home",
    "/app",
    "/dev",
    "/boot",
    "/usr",
    "/bin",
    "/lib",
    "/lost+found",
    "/media",
    "/mnt",
    "/run",
    "/srv",
    "/sbin",
    "/opt",
    "/var",
    "/tmp/..",  # nosec
    "/.git/",
    "/.github/",
    "/.gitconfig",
    "/.bashrc",
    "/.zshrc",
    "/.profile",
    "../",
    "~",
    "$HOME",
    "${HOME}",
]

# Credential/secret file patterns that must be blocked even when they live
# inside an otherwise-allowed root (e.g. a bound session workspace or an
# ALLOWED_PATHS entry). Unlike the broad directory entries in BLOCKED_PATHS
# above (which only apply as a fallback when no allow-list entry matches),
# these are checked unconditionally because no legitimate agent workflow
# needs to read another principal's SSH keys, cloud credentials, or shell
# history, regardless of which directory they happen to live under.
CREDENTIAL_FILE_PATTERNS = [
    "/.ssh",
    "/.bash_history",
    "/.zsh_history",
    "/.git-credentials",
    "/.npmrc",
    "/.docker",
    "/.aws",
    "/.gcloud",
    "known_hosts",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "authorized_keys",
    "/.env",
]

MAX_SCRIPT_SIZE_BYTES = 10 * 1024
MAX_LINE_LENGTH = 1000
MAX_STRING_ENTROPY = 5.5

GH_REPO_ACTION_INDEX = 2
GH_PROJECT_SUBCOMMAND_INDEX = 2

# gh project <subcommand> allowlist (board discovery + item CRUD only).
GH_PROJECT_ALLOWED_SUBCOMMANDS: frozenset[str] = frozenset(
    [
        "list",
        "view",
        "field-list",
        "item-list",
        "item-add",
        "item-create",
        "item-edit",
        "item-delete",
        "item-archive",
    ]
)

GH_PROJECT_READ_SUBCOMMANDS: frozenset[str] = frozenset(
    ["list", "view", "field-list", "item-list"]
)

GH_PROJECT_WRITE_SUBCOMMANDS: frozenset[str] = frozenset(
    ["item-add", "item-create", "item-edit", "item-delete", "item-archive"]
)
MIN_INTERPRETER_COMMAND_LENGTH = 2

SHELL_METACHARACTERS = [
    ";",
    "|",
    "&",
    "`",
    "$",
    "(",
    ")",
    "<",
    ">",
    "\n",
    "\r",
    "\\x",
    "\\u",
    "\\0",
]

BLOCKED_SEQUENCES = [
    "$(",
    "${",
    "`",
    "\\x",
    "\\u",
    "\\0",
    "\x00",
]

DANGEROUS_CONTENT_PATTERNS = {
    "python": [
        r"(?m)^\s*import\s+",
        r"(?m)^\s*from\s+.*import",
        r"__import__",
        r"importlib",
        r"imp\.",
        r"eval\(",
        r"exec\(",
        r"compile\(",
        r"globals\(",
        r"locals\(",
        r"breakpoint",
        r"help\(",
        r"memoryview",
        r"__builtins__",
        r"__globals__",
        r"__code__",
        r"__closure__",
        r"__subclasses__",
        r"__bases__",
        r"__mro__",
        r"__dict__",
        r"__class__",
        r"__loader__",
        r"__spec__",
        r"__annotations__",
        r"getattr\(",
        r"setattr\(",
        r"delattr\(",
        r"hasattr\(",
        r"vars\(",
        r"dir\(",
        r"type\(",
        r"id\(",
        r"os\.",
        r"sys\.",
        r"subprocess",
        r"shlex",
        r"open\(",
        r"input\(",
        r"print\s*>>",
        r"\.format\(",
        r"%[sdf]",
        r"f['\"]",
        r"yield from",
        r"async def",
        r"await\s",
        r"socket",
        r"urllib",
        r"requests",
        r"http",
    ],
    "node": [
        r"eval\(",
        r"new Function",
        r"Function\(",
        r"setInterval",
        r"setImmediate",
        r"Wasm",
        r"WebAssembly",
        r"__proto__",
        r"prototype",
        r"constructor",
        r"Reflect",
        r"Proxy",
        r"this\.constructor",
        r"global",
        r"globalThis",
        r"with\s*\(",
        r"debugger",
        # Only block the Node.js built-in 'net' module import, not substrings like "network"
        r"require\s*\(\s*['\"]net['\"]\s*\)",
    ],
    "common": [
        r"/etc/",
        r"/var/",
        r"/usr/",
        r"/bin/",
        r"/dev/",
        r"/proc/",
        r"/sys/",
        r"base64",
        r"b64decode",
        # Only flag suspicious Buffer hex-decode patterns, not legitimate digest('hex') calls
        r"Buffer\.from\s*\(.*['\"]hex['\"]\s*\)",
        r"codecs",
        r"rot13",
        # Match only as function calls to avoid false positives on variable/method names
        r"\bunescape\s*\(",
        r"\bescape\s*\(",
        r"String\.fromCharCode",
        # Blanket Buffer match removed — the specific hex-decode pattern above covers the real threat
        r"\$\(",
        r"\\x",
        r"\\u",
        r"unlink",
        r"rmdir",
        # Tightened: only flag explicit filesystem remove calls, not removeEventListener etc.
        r"\bos\.remove\s*\(|fs\.rm(?:dir)?\s*\(",
        r"system\s*\(",
        r"\|\s*[\"']sh[\"']",
        r"\|\s*[\"']bash[\"']",
        r"[\"'].*[\"']\s*\|\s*getline",
        r"awk\s+.*['\"].*BEGIN",
        r"popen\(",
    ],
}

SAFE_COMMANDS: dict[str, list[str]] = {
    "ls": ["-l", "-a", "-h", "-R", "-t", "-S", "-r", "--color", "-1", "-d", "-i"],
    "cat": ["-n", "-b", "-s", "-E", "-T", "-A"],
    "head": ["-n", "-c", "-q", "-v"],
    "tail": ["-n", "-c", "-f", "-q", "-v", "-F"],
    "wc": ["-l", "-w", "-c", "-m", "-L"],
    "find": [
        "-name",
        "-iname",
        "-type",
        "-size",
        "-mtime",
        "-atime",
        "-ctime",
        "-maxdepth",
        "-mindepth",
        "-empty",
        "-readable",
        "-writable",
        "-executable",
        "-print",
        "-print0",
        "-ls",
        "-path",
        "-ipath",
        "-regex",
        "-iregex",
        "-not",
        "-a",
        "-o",
    ],
    "pwd": ["-L", "-P"],
    "tree": [
        "-a",
        "-d",
        "-L",
        "-P",
        "-I",
        "-f",
        "-i",
        "-C",
        "-J",
        "-D",
        "-h",
        "--dirsfirst",
    ],
    "file": ["-b", "-i", "-L", "-z", "-s", "-f"],
    "stat": ["-c", "-f", "-L", "-t"],
    "diff": ["-u", "-c", "-r", "-q", "-s", "-i", "-w", "-b", "-B", "-y", "--color"],
    "mkdir": ["-p", "-v", "-m"],
    "touch": ["-a", "-m", "-t", "-d", "-c"],
    # -p and -a are removed: they preserve setuid/setgid bits and all metadata
    # (archive mode), which can silently recreate privilege-escalation paths.
    "cp": ["-r", "-R", "-v", "-i", "-n", "-u", "-L"],
    "mv": ["-v", "-i", "-n", "-u"],
    # -f is removed: prevents rm -rf mass-deletion accidents.
    "rm": ["-r", "-R", "-v", "-i", "-I"],
    "rmdir": ["-p", "-v", "--ignore-fail-on-non-empty"],
    # -i removed: reading a patch from a file the agent specifies is fine via
    # stdin; allowing -i lets the agent point at arbitrary file paths as input.
    "patch": ["-p0", "-p1", "-p2", "-u", "-N", "-R", "--dry-run"],
    "grep": [
        "-r",
        "-R",
        "-i",
        "-v",
        "-n",
        "-c",
        "-l",
        "-L",
        "-w",
        "-x",
        "-E",
        "-F",
        "-A",
        "-B",
        "-C",
        "-o",
        "-q",
        "-s",
        "-H",
        "-h",
        "--color",
        "-e",
        "-f",
    ],
    "sort": ["-r", "-n", "-u", "-k", "-t", "-f", "-h", "-V", "-M", "-c", "-C"],
    "uniq": ["-c", "-d", "-u", "-i", "-f", "-s", "-w"],
    "sed": ["-n", "-e", "-f", "-i", "-r", "-E", "-s", "--sandbox"],
    "ag": [
        "-i",
        "-l",
        "-L",
        "-c",
        "-n",
        "-w",
        "-Q",
        "-G",
        "-g",
        "--hidden",
        "-A",
        "-B",
        "-C",
    ],
    "rg": [
        "-i",
        "-l",
        "-c",
        "-n",
        "-w",
        "-F",
        "-g",
        "-t",
        "-T",
        "-A",
        "-B",
        "-C",
        "--hidden",
        "--no-ignore",
        "-e",
        "-f",
        "--json",
        "--stats",
    ],
    "echo": ["-n", "-e", "-E"],
    "which": ["-a"],
    "whereis": ["-b", "-m", "-s", "-u"],
    "locate": ["-i", "-c", "-l", "-n", "-r", "-e"],
    "date": ["-u", "-R", "-I", "-d", "+"],
    "df": ["-h", "-H", "-T", "-t", "-x", "-a", "-i", "-l"],
    "du": ["-h", "-s", "-c", "-d", "-a", "-b", "-k", "-m", "-x", "--max-depth"],
    "git": [
        "add",
        "apply",
        "branch",
        "checkout",
        "cherry-pick",
        "clean",
        "clone",
        "commit",
        "diff",
        "fetch",
        "log",
        "ls-files",
        "ls-tree",
        "cat-file",
        "merge",
        "merge-base",
        "pull",
        "push",
        "rebase",
        "remote",
        "reset",
        "rev-parse",
        "show",
        "status",
        "stash",
        "tag",
        "ls-remote",
        "mv",
        "rm",
        "restore",
        "switch",
        "describe",
        "grep",
        "symbolic-ref",
        "bisect",
        "reflog",
        "config",
        "version",
    ],
    "gh": ["pr", "search", "repo", "project"],
    "python": ["-V", "--version", "-h", "--help"],
    "python3": ["-V", "--version", "-h", "--help"],
    "node": ["-v", "--version", "-h", "--help"],
    # Package managers for ephemeral/test scaffolding (installs stay path-gated).
    "pip": [
        "install",
        "uninstall",
        "list",
        "show",
        "freeze",
        "check",
        "--version",
        "-V",
        "-h",
        "--help",
        "-q",
        "--quiet",
        "--user",
        "--upgrade",
        "-U",
        "--break-system-packages",
        "--no-cache-dir",
        "-r",
        "--requirement",
    ],
    "pip3": [
        "install",
        "uninstall",
        "list",
        "show",
        "freeze",
        "check",
        "--version",
        "-V",
        "-h",
        "--help",
        "-q",
        "--quiet",
        "--user",
        "--upgrade",
        "-U",
        "--break-system-packages",
        "--no-cache-dir",
        "-r",
        "--requirement",
    ],
    "npm": [
        "install",
        "i",
        "init",
        "pkg",
        "run",
        "test",
        "build",
        "ci",
        "ls",
        "list",
        "pack",
        "exec",
        "--prefix",
        "--production",
        "--save-dev",
        "-D",
        "--save-exact",
        "-E",
        "--save",
        "-S",
        "--legacy-peer-deps",
        "--force",
        "--silent",
        "--loglevel",
        "--no-audit",
        "--no-fund",
        "-y",
        "--yes",
    ],
    "npx": [
        "--yes",
        "--no",
        "-y",
        "-p",
        "--package",
        "--call",
        "-c",
        "--ignore-existing",
        "--no-install",
        # TestMu / Playwright toolchain (code-executor image)
        "playwright",
        "playwright-node-sdk",
        "@lambdatest/playwright-node-sdk",
        "hyperexecute",
        "setup",
        "add-script",
        "npe",
        # BuildWright (AI workflow CLI — init/sync/update; not /bw-* slash cmds)
        "buildwright",
        # OpenSpec CLI (global bin or npx @fission-ai/openspec)
        "openspec",
        "@fission-ai/openspec",
        # Read-only TypeScript check (npx tsc --noEmit …)
        "tsc",
        # Common Node test runners (local project bins via npx)
        "mocha",
        "jest",
        "vitest",
        "jasmine",
        "cucumber",
        "wdio",
        "@wdio/cli",
        # Official Playwright test package (npx @playwright/test test …)
        "@playwright/test",
        # Lighthouse CLI (code-executor has @lhci/cli; npx fetches lighthouse)
        "lighthouse",
        "@lhci/cli",
    ],
    # BuildWright CLI (global or node_modules/.bin). Slash commands remain
    # markdown workflows under .buildwright/commands/ — agents follow those via
    # file reads; these entries only cover package lifecycle / sync.
    "buildwright": [
        "init",
        "sync",
        "update",
        "--version",
        "-V",
        "-h",
        "--help",
    ],
    # Make (Go service-template / BuildWright verify). Empty flag list = any
    # argv allowed (targets + VAR=value overrides), matching ``tsc``. Write access
    # is still required via WRITE_COMMANDS.
    "make": [],
    # Empty flag list = any tsc argv allowed (agents use --noEmit / -p / --project).
    "tsc": [],
    # Empty list = any vitest argv (run / related / file paths / --coverage).
    # Mirrors ``tsc``: first positional may be a test path, not a subcommand.
    "vitest": [],
    # Empty list = any lighthouse argv (URL + --extra-headers / chrome flags).
    "lighthouse": [],
    "lhci": [
        "autorun",
        "collect",
        "assert",
        "upload",
        "healthcheck",
        "--version",
        "-V",
        "-h",
        "--help",
    ],
    "playwright": [
        "test",
        "install",
        "install-deps",
        "show-report",
        "show-trace",
        "codegen",
        "install-chrome",
        "install-chromium",
        "install-webkit",
        "install-firefox",
        "install-msedge",
        "--version",
        "-V",
        "-h",
        "--help",
    ],
    "hyperexecute": [],
    "playwright-node-sdk": [],
    "uv": [
        "run",
        "sync",
        "pip",
        "add",
        "remove",
        "lock",
        "tree",
        "version",
        "--version",
    ],
    # `uvx <tool>` runs *tool* in an ephemeral, isolated venv — the tool name
    # itself is the subcommand allowlist, so only these two vetted tools can
    # be invoked this way (no generic passthrough like `uv run`).
    "uvx": [
        "ruff",
        "pytest",
        "--version",
    ],
    # Atlas CLI (db-schema migrations). Top-level subcommands only; nested
    # verbs like `migrate hash` / `migrate lint` pass once `migrate` is allowed.
    "atlas": [
        "migrate",
        "schema",
        "version",
        "login",
        "--version",
        "-h",
        "--help",
    ],
    # OpenSpec CLI (spec_agent lifecycle + skills). Top-level subcommands only;
    # nested verbs (`new change`, `instructions apply`) pass once the top-level
    # token is allowed. Write subcommands are gated via OPENSPEC_WRITE_SUBCOMMANDS.
    "openspec": [
        "init",
        "update",
        "list",
        "view",
        "change",
        "archive",
        "spec",
        "config",
        "schema",
        "workspace",
        "context-store",
        "initiative",
        "validate",
        "show",
        "feedback",
        "completion",
        "status",
        "instructions",
        "templates",
        "schemas",
        "new",
        "set",
        "help",
        "doctor",
        "context",
        "workset",
        "--version",
        "-V",
        "-h",
        "--help",
        "--no-color",
    ],
}

# Commands that modify the filesystem — callers require write access.
WRITE_COMMANDS: frozenset[str] = frozenset(
    [
        "mkdir",
        "touch",
        "cp",
        "mv",
        "rm",
        "rmdir",
        "patch",
        "git",
        "gh",
        "sed",
        "pip",
        "pip3",
        "npm",
        "atlas",
        "buildwright",
        "make",
        "openspec",
        "hyperexecute",
        "playwright-node-sdk",
    ]
)

# git subcommands that perform writes (commit, push, branch create, etc.).
# git subcommands NOT in this set (status, log, diff, show, fetch, …) are
# treated as read-only and do not require write access.
GIT_WRITE_SUBCOMMANDS: frozenset[str] = frozenset(
    [
        "add",
        "apply",
        "branch",  # without -d/-D it creates
        "checkout",
        "cherry-pick",
        "clean",
        "commit",
        "merge",
        "pull",
        "push",
        "rebase",
        "reset",
        "restore",
        "stash",
        "switch",
        "tag",
        "mv",
        "rm",
    ]
)

# gh subcommands that perform writes.
GH_WRITE_SUBCOMMANDS: frozenset[str] = frozenset(["pr", "repo"])

# openspec subcommands that modify the filesystem or global config.
# Read-only verbs (list/status/validate/show/instructions/…) stay ungated so
# the spec-review agent can use them without write access.
OPENSPEC_WRITE_SUBCOMMANDS: frozenset[str] = frozenset(
    [
        "init",
        "update",
        "archive",
        "new",
        "set",
        "config",
        "schema",
        "workspace",
        "context-store",
        "initiative",
        "completion",
        "workset",
    ]
)


def resolve_command_path(arg: str, working_directory: str | None) -> str:
    """Join a relative path arg onto *working_directory* when provided."""
    if not working_directory or not arg or arg.startswith("-"):
        return arg
    if os.path.isabs(arg) or arg in {".", ".."}:
        return arg
    return os.path.join(working_directory, arg)


def is_filesystem_root_path(path: str) -> bool:
    """True for ``/`` (and equivalent spellings).

    Do not put ``/`` in ``BLOCKED_PATHS`` — ``"/" in path`` matches every Unix path.
    """
    if not path:
        return False
    compact = path.replace("\\", "/")
    while "//" in compact:
        compact = compact.replace("//", "/")
    return compact == "/"


def is_write_command(command: list[str]) -> bool:
    """Return True when *command* performs a write requiring write access."""
    if not command:
        return False
    cmd_name = os.path.basename(command[0])
    if cmd_name not in WRITE_COMMANDS:
        return False
    if cmd_name == "git" and len(command) > 1:
        return command[1] in GIT_WRITE_SUBCOMMANDS
    if cmd_name == "gh" and len(command) > 1:
        if command[1] == "project" and len(command) > 2:
            return command[2] in GH_PROJECT_WRITE_SUBCOMMANDS
        return command[1] in GH_WRITE_SUBCOMMANDS
    if cmd_name == "openspec":
        subcommand = next(
            (part for part in command[1:] if not part.startswith("-")),
            None,
        )
        return subcommand in OPENSPEC_WRITE_SUBCOMMANDS
    if cmd_name == "sed":
        return any(a in ("-i", "--in-place") for a in command[1:])
    return True
