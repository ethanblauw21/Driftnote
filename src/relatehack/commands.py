"""Command anchors: lessons about running programs, not about code.

An agent's shell command (the Bash or PowerShell tool) is split into invocations: the program each pipeline
segment runs and its arguments. A command lesson anchors to a program, optionally narrowed by arguments
(`cmd:git push --force`) and by where it applies (`os:windows`, `shell:powershell`, `host:<name>`, `repo:<id>`,
`remote:<glob>`). It shows before a command that runs that program, with those arguments in that order, in a
matching environment.

The parser is deliberately shallow. It splits on `&& || ; | newline $( ) backtick` outside quotes, skips env
assignments and wrappers (`sudo`, `env`, `time`, `&`, ...), and normalises the program to its lower-case base
name without `.exe/.cmd/.bat/.com`. It looks inside `bash -c "..."`, `powershell -Command "..."` and
`cmd /c ...`, because on Windows agents often reach PowerShell through Bash. It never runs anything."""
from __future__ import annotations

import fnmatch
import re
import shlex
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path

SHELLS = ("bash", "powershell")
OSES = ("windows", "linux", "macos")
WHERE_KEYS = ("os", "host", "shell", "repo", "remote")
# Keys whose value names something outside this machine's own setup (a project, an org or account). Exports leave
# them out unless asked, because a work repo's name or remote would name the employer (docs/upkeep.md, "Work repos
# and redaction").
SCOPED_KEYS = ("repo", "remote")
WRAPPERS = {"sudo", "env", "time", "exec", "command", "nohup", "nice", "&", "call", "builtin", "doas",
            # shell keywords that precede a command: `if git diff --quiet; then make; fi`
            "do", "then", "else", "elif", "if", "while", "until", "!", "{", "("}
NO_COMMAND = {"for", "case", "select", "function", "fi", "done", "esac", "}", "in"}
_WRAPPER_TAKES_ARG = {"-u", "-g", "-n", "--user", "--group"}
_INNER = {"bash": "bash", "sh": "bash", "zsh": "bash", "dash": "bash", "pwsh": "powershell",
          "powershell": "powershell", "cmd": "cmd"}
_STRIP = (".exe", ".cmd", ".bat", ".com")
MAX_DEPTH = 3
# PowerShell's built-in aliases (5.1 and 7). An invocation of an alias also counts as its cmdlet, so a lesson on
# cmd:where-object matches `? Name`, and one on cmd:curl still matches what Windows PowerShell 5.1 runs as
# Invoke-WebRequest.
PS_ALIASES = {
    "?": "where-object", "where": "where-object", "%": "foreach-object", "foreach": "foreach-object",
    "ft": "format-table", "fl": "format-list", "fw": "format-wide", "gci": "get-childitem", "ls": "get-childitem",
    "dir": "get-childitem", "gc": "get-content", "cat": "get-content", "type": "get-content",
    "cd": "set-location", "sl": "set-location", "chdir": "set-location", "pwd": "get-location",
    "gl": "get-location", "echo": "write-output", "write": "write-output", "cp": "copy-item", "copy": "copy-item",
    "cpi": "copy-item", "mv": "move-item", "move": "move-item", "mi": "move-item", "rm": "remove-item",
    "del": "remove-item", "erase": "remove-item", "ri": "remove-item", "rd": "remove-item", "rmdir": "remove-item",
    "ni": "new-item", "iwr": "invoke-webrequest", "curl": "invoke-webrequest", "wget": "invoke-webrequest",
    "irm": "invoke-restmethod", "iex": "invoke-expression", "gps": "get-process", "ps": "get-process",
    "kill": "stop-process", "spps": "stop-process", "sleep": "start-sleep", "select": "select-object",
    "sort": "sort-object", "gm": "get-member", "measure": "measure-object", "cls": "clear-host",
    "clear": "clear-host", "gcm": "get-command", "ipmo": "import-module", "start": "start-process",
    "saps": "start-process", "gsv": "get-service", "gi": "get-item", "gp": "get-itemproperty",
    "tee": "tee-object", "man": "get-help", "help": "get-help", "icm": "invoke-command", "gal": "get-alias",
}


@dataclass
class Invocation:
    name: str
    args: list[str] = field(default_factory=list)
    shell: str = "bash"
    also: list[str] = field(default_factory=list)  # other names it runs as: a PowerShell alias's cmdlet

    def names(self) -> list[str]:
        return [self.name, *self.also]


def norm(prog: str) -> str:
    """'C:\\Tools\\npx.CMD' -> 'npx'; './deploy.sh' -> 'deploy.sh'; 'Set-ExecutionPolicy' -> 'set-executionpolicy'."""
    p = prog.strip().strip("'\"").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    for s in _STRIP:
        if p.endswith(s) and len(p) > len(s):
            return p[: -len(s)]
    return p


def _segments(text: str, shell: str) -> list[str]:
    """Split on command separators outside quotes. PowerShell uses ` as its escape character, not a separator."""
    out, buf, quote, i = [], [], None, 0
    seps2 = ("&&", "||", "$(")
    seps1 = (";", "|", "\n", ")") + (("`",) if shell == "bash" else ())
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and shell == "bash" and i + 1 < len(text):
                buf.append(ch)
                i += 1
                ch = text[i]
            buf.append(ch)
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if text[i:i + 2] in seps2:
            out.append("".join(buf))
            buf = []
            i += 2
            continue
        if ch in seps1 or (ch == "&" and shell == "bash" and text[i + 1:i + 2] != ">"
                           and (not buf or buf[-1] != ">")):
            out.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    out.append("".join(buf))
    return [s.strip() for s in out if s.strip()]


def _tokens(seg: str, shell: str) -> list[str]:
    """Tokens with quotes removed. Backslashes stay literal even for bash: agents on Windows write
    `.\\scripts\\x.ps1` and `C:\\Tools\\npx.cmd` in Bash commands, and the program name matters more here than
    bash's escaping rules."""
    if shell == "powershell":
        return _ps_split(seg)
    try:
        lex = shlex.shlex(seg, posix=False)
        lex.whitespace_split, lex.commenters = True, ""
        return [_unquote(x) for x in lex]
    except ValueError:  # unbalanced quotes: a half-typed command still names its program
        return seg.split()


def _unquote(tok: str) -> str:
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "'\"":
        return tok[1:-1]
    return tok


def _ps_split(seg: str) -> list[str]:
    """PowerShell-ish tokens: whitespace outside quotes; quotes removed; ` escapes the next character."""
    out, buf, quote, i, started = [], [], None, 0, False
    while i < len(seg):
        ch = seg[i]
        if ch == "`" and i + 1 < len(seg):
            buf.append(seg[i + 1])
            started, i = True, i + 2
            continue
        if quote:
            if ch == quote:
                quote = None
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote, started = ch, True
        elif ch.isspace():
            if started:
                out.append("".join(buf))
                buf, started = [], False
        else:
            buf.append(ch)
            started = True
        i += 1
    if started:
        out.append("".join(buf))
    return out


def invocations(text: str, shell: str = "bash", _depth: int = 0) -> list[Invocation]:
    """Every program a command line would run, outermost first."""
    shell = shell if shell in SHELLS else "bash"
    out: list[Invocation] = []
    for seg in _segments(text or "", shell):
        toks = _tokens(seg, shell)
        i = 0
        while i < len(toks):
            t = toks[i]
            if shell == "bash" and "=" in t and not t.startswith(("=", "-")) and t.split("=", 1)[0].isidentifier():
                i += 1  # FOO=bar cmd
                continue
            if t.lower() in WRAPPERS:
                i += 1
                while i < len(toks) and toks[i].startswith("-"):
                    i += 2 if toks[i] in _WRAPPER_TAKES_ARG else 1
                continue
            if shell == "bash" and t in (".", "source") or shell == "powershell" and t == ".":
                i += 1  # sourcing: the script is the program
                continue
            break
        if i >= len(toks) or toks[i] in NO_COMMAND:
            continue
        name, args = norm(toks[i]), toks[i + 1:]
        if not name or name.startswith(("(", "{", "$", "@")):
            continue
        also = [PS_ALIASES[name]] if shell == "powershell" and name in PS_ALIASES else []
        out.append(Invocation(name, args, shell, also))
        inner = _INNER.get(name)
        if inner and _depth < MAX_DEPTH:
            out += _inner(inner, args, _depth)
    return out


def _inner(inner: str, args: list[str], depth: int) -> list[Invocation]:
    low = [a.lower() for a in args]
    if inner == "cmd":
        for flag in ("/c", "/k"):
            if flag in low:
                return invocations(" ".join(args[low.index(flag) + 1:]), "bash", depth + 1)
        return []
    if inner == "bash":
        if "-c" in low and low.index("-c") + 1 < len(args):
            return invocations(args[low.index("-c") + 1], "bash", depth + 1)
        return []
    for j, a in enumerate(low):  # PowerShell flags match any unique prefix; agents use -c, -Command, -File
        if a in ("-c", "-command", "-com", "-comm", "-comman", "-cmd") and j + 1 < len(args):
            return invocations(" ".join(args[j + 1:]), "powershell", depth + 1)
        if a in ("-f", "-file", "-fi", "-fil") and j + 1 < len(args):
            return [Invocation(norm(args[j + 1]), args[j + 2:], "powershell")]
    return []


# ---- anchors --------------------------------------------------------------------------------

def parse_ref(ref: str) -> tuple[str, list[str]]:
    """'cmd:git push --force' -> ('git', ['push', '--force'])."""
    body = ref.strip()[4:].strip() if ref.strip().lower().startswith("cmd:") else ref.strip()
    toks = _tokens(body, "bash")
    if not toks:
        raise ValueError("a command anchor names a program, e.g. cmd:npx or cmd:git push")
    return norm(toks[0]), toks[1:]


def canonical(name: str, args: list[str]) -> str:
    return "cmd:" + " ".join([name, *args])


def here(root: Path | str | None = None, repo: str | None = None) -> dict[str, str]:
    """The environment a hook runs in (shell comes from the tool). With `repo`, the project's repo id; with `root`,
    the normalised `origin` URL of the git checkout it is in, read from the files (no git subprocess)."""
    os_ = "windows" if sys.platform == "win32" else "macos" if sys.platform == "darwin" else "linux"
    out = {"os": os_, "host": socket.gethostname().lower()}
    if repo:
        out["repo"] = repo.lower()
    if root is not None:
        remote = origin(Path(root))
        if remote:
            out["remote"] = remote
    return out


# ---- the origin remote, from .git/config --------------------------------------------------
# The hook runs before every shell command, and a git subprocess on Windows is not cheap, so the remote is read
# from the files. A worktree or a submodule has a `.git` file (`gitdir: <path>`) instead of a directory; a
# worktree's git dir has a `commondir` file pointing at the main git dir, which holds the config.

def toplevel(start: Path) -> Path | None:
    """The checkout containing `start`: the nearest folder (walking up) with a `.git` directory or file."""
    try:
        start = start.resolve()
    except OSError:
        return None
    for d in (start, *start.parents):
        if (d / ".git").exists():
            return d
    return None


def git_dir(start: Path) -> Path | None:
    """The git dir of the checkout containing `start` (walking up), or None."""
    try:
        start = start.resolve()
    except OSError:
        return None
    for d in (start, *start.parents):
        dot = d / ".git"
        try:
            if dot.is_dir():
                return dot
            if dot.is_file():
                text = dot.read_text(encoding="utf-8", errors="replace").strip()
                if text.lower().startswith("gitdir:"):
                    g = Path(text[7:].strip())
                    return (g if g.is_absolute() else d / g).resolve()
                return None
        except OSError:
            return None
    return None


def _config_path(gd: Path) -> Path:
    common = gd / "commondir"
    try:
        if common.is_file():
            c = Path(common.read_text(encoding="utf-8", errors="replace").strip())
            return (c if c.is_absolute() else gd / c).resolve() / "config"
    except OSError:
        pass
    return gd / "config"


_SECTION = re.compile(r'^\s*\[\s*remote\s+"origin"\s*\]', re.I)


def origin(start: Path) -> str | None:
    """The `origin` remote's URL for the checkout containing `start`, normalised (`normalise_remote`)."""
    gd = git_dir(start)
    if gd is None:
        return None
    try:
        lines = _config_path(gd).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    inside = False
    for ln in lines:
        t = ln.strip()
        if t.startswith("["):
            inside = bool(_SECTION.match(t))
            continue
        if inside:
            k, sep, v = t.partition("=")
            if sep and k.strip().lower() == "url":
                return normalise_remote(v.strip().strip('"')) or None
    return None


def normalise_remote(url: str) -> str:
    """'git@github.com:Owner/Name.git', 'https://user@github.com/owner/name/', 'ssh://git@github.com:22/owner/name'
    -> 'github.com/owner/name'. Lower-case, no scheme, user, port, `.git` or trailing slash. A local path stays a
    path (slashes forward). Works on globs too: `*` passes through."""
    u = url.strip().replace("\\", "/")
    m = re.match(r"^[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)(?::\d+)?/(.*)$", u, re.I)
    if m:
        host, path = m.groups()
    else:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):(?!/)(.*)$", u)  # scp-like: [user@]host:path (not C:/x)
        if m and len(m.group(1)) > 1:
            host, path = m.groups()
        else:
            return u.rstrip("/").lower()
    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    return f"{host}/{path}".lower().rstrip("/")


def parse_where(items: list[str] | str | None) -> str | None:
    """['os:windows', 'shell:powershell', 'host:this'] -> 'os:windows,shell:powershell,host:<this machine>'
    (canonical: sorted keys, lower-case). None or [] means anywhere."""
    if not items:
        return None
    if isinstance(items, str):
        items = [items]
    items = [x for it in items for x in str(it).replace(";", ",").split(",")]  # --where os:windows,shell:bash
    conds: dict[str, str] = {}
    for raw in items:
        raw = raw.strip().lower()
        if not raw:
            continue
        k, sep, v = raw.partition(":")
        if not sep or k not in WHERE_KEYS or not v:
            raise ValueError(f"where entries are os:<{'|'.join(OSES)}>, shell:<{'|'.join(SHELLS)}>, "
                             f"host:<name|this>, repo:<repo id> or remote:<host/owner/name glob>; got {raw!r}")
        if k == "os" and v not in OSES:
            raise ValueError(f"os must be one of {OSES}")
        if k == "shell" and v not in SHELLS:
            raise ValueError(f"shell must be one of {SHELLS}")
        if k == "host" and v == "this":
            v = here()["host"]
        if k == "remote":
            v = normalise_remote(v)
        if k in ("repo", "remote") and "," in v:
            raise ValueError(f"{k} cannot contain a comma")
        conds[k] = v
    return ",".join(f"{k}:{conds[k]}" for k in sorted(conds)) or None


def where_matches(where: str | None, ctx: dict[str, str]) -> bool:
    """Every condition holds in `ctx`. `remote` is an fnmatch glob against the normalised origin URL; the rest
    are exact. A condition on something `ctx` doesn't know (no origin remote, no repo id) does not hold."""
    if not where:
        return True
    for c in where.split(","):
        k, _, v = c.partition(":")
        got = ctx.get(k)
        if got is None:
            return False
        if k == "remote":
            if not fnmatch.fnmatchcase(got.lower(), v):
                return False
        elif got.lower() != v:
            return False
    return True


def scoped(where: str | None) -> bool:
    """Whether a lesson's `where` names a repo or a remote (see SCOPED_KEYS)."""
    return bool(where) and any(c.partition(":")[0] in SCOPED_KEYS for c in where.split(","))


def _arg_matcher(w: str):
    """An exact, case-insensitive match, or with a `*` in it, a glob against one whole argument. `*` is the only
    wildcard (any run of characters, including none); `?` and `[` stay literal, since they turn up in real
    arguments. `*:*` is "an argument shaped like <rev>:<path>" (docs/precision.md section 4)."""
    w = w.lower()
    if "*" not in w:
        return lambda g: g == w
    rx = re.compile(".*".join(re.escape(part) for part in w.split("*")), re.S)
    return lambda g: rx.fullmatch(g) is not None


def args_match(want: list[str], got: list[str]) -> bool:
    """Every wanted argument matches one of the invocation's arguments, in order (case-insensitive; a wanted
    argument containing `*` is a glob, see `_arg_matcher`)."""
    it = iter(a.lower() for a in got)
    return all(any(m(g) for g in it) for m in map(_arg_matcher, want))
