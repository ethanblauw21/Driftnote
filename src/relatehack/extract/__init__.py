"""Walk a repo, run the language front-ends, and resolve references across files.

Resolution rule: bind a reference only when one target is provable. Order:
  self./this. member of the enclosing class (0.9) -> enclosing or module-level definition (1.0)
  -> import binding, following re-exports (1.0) -> builtin/global (1.0, External)
  -> the only repo symbol with that name (0.5, resolved=False: a candidate, not a fact)
  -> Unresolved, keeping the raw name.
A dependency is never bound to an in-repo symbol: anything reached through an import of a
non-repo module goes to an External node.
"""

import builtins
import posixpath
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .. import EXTRACTOR_VERSION
from ..hashing import (HASH_FORMULA, body_tokens, edge_key, external_id, file_id, name_tokens, shape_hash,
                       symbol_id, unresolved_id)
from . import python, typescript
from .model import Binding, FileFacts, Ref, Sym

FRONTENDS = {".py": python.extract, ".ts": typescript.extract, ".tsx": typescript.extract,
             ".mts": typescript.extract, ".cts": typescript.extract,
             ".js": typescript.extract, ".jsx": typescript.extract, ".mjs": typescript.extract,
             ".cjs": typescript.extract}
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "dist", "build", "__pycache__", ".cache", "coverage",
             ".next", ".nuxt", ".svelte-kit", ".turbo", ".firebase", "bower_components"}
MAX_JS_BYTES = 512_000  # bigger .js files are almost always bundled or vendored, not source

PY_BUILTINS = set(dir(builtins))
TS_GLOBALS = {
    "console", "Math", "JSON", "Object", "Array", "Promise", "Error", "TypeError", "RangeError", "Symbol",
    "Number", "String", "Boolean", "Date", "RegExp", "Map", "Set", "WeakMap", "WeakSet", "WeakRef", "Reflect",
    "Proxy", "BigInt", "setTimeout", "clearTimeout", "setInterval", "clearInterval", "queueMicrotask",
    "structuredClone", "globalThis", "window", "document", "process", "require", "parseInt", "parseFloat",
    "isNaN", "isFinite", "encodeURIComponent", "decodeURIComponent", "AbortController", "AbortSignal",
    "EventTarget", "Event", "CustomEvent", "fetch", "URL", "URLSearchParams", "TextEncoder", "TextDecoder",
}
FLOOR = 0.5


@dataclass
class Extraction:
    repo: dict
    snapshot: dict
    files: list[dict] = field(default_factory=list)
    symbols: list[dict] = field(default_factory=list)
    externals: dict[str, dict] = field(default_factory=dict)
    unresolved: dict[str, dict] = field(default_factory=dict)
    edges: dict[str, list[dict]] = field(default_factory=dict)  # rel type -> rows
    bodies: dict[str, str] = field(default_factory=dict)  # symbol id -> normalized source (embedding input)
    broken: list[str] = field(default_factory=list)  # paths that didn't parse cleanly (see store.ingest)

    def counts(self) -> dict[str, int]:
        c = {"File": len(self.files), "Symbol": len(self.symbols), "External": len(self.externals),
             "Unresolved": len(self.unresolved)}
        c.update({k: len(v) for k, v in self.edges.items()})
        return c


def _no_window() -> dict:
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}


def _git(root: Path, *args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                             stdin=subprocess.DEVNULL, check=True, **_no_window())
        return out.stdout
    except (OSError, subprocess.CalledProcessError):
        return None


def list_files(root: Path, include: list[str] | None = None) -> list[str]:
    listed = _git(root, "ls-files", "--cached", "--others", "--exclude-standard")
    if listed is not None:
        paths = listed.splitlines()
    else:
        paths = [p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()]
    out = []
    for p in paths:
        if Path(p).suffix not in FRONTENDS or p.endswith((".d.ts", ".min.js", ".bundle.js")):
            continue
        if SKIP_DIRS.intersection(p.split("/")[:-1]):
            continue
        if include and not any(p.startswith(i) for i in include):
            continue
        out.append(p)
    return sorted(out)


# ---- module resolution -------------------------------------------------------------------

def _py_module(path: str) -> str:
    mod = path[:-3].replace("/", ".")
    return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod


class _Modules:
    def __init__(self, paths: list[str]):
        self.paths = set(paths)
        self.py_exact: dict[str, str] = {}
        suffix: dict[str, set[str]] = {}
        for p in paths:
            if p.endswith(".py"):
                mod = _py_module(p)
                self.py_exact[mod] = p
                parts = mod.split(".")
                for i in range(len(parts)):
                    suffix.setdefault(".".join(parts[i:]), set()).add(p)
        # An absolute import matches a module by dotted suffix (handles src/ layouts), only if unique.
        self.py_suffix = {k: next(iter(v)) for k, v in suffix.items() if len(v) == 1}

    def py_absolute(self, mod: str) -> str | None:
        return self.py_suffix.get(mod)

    def py_relative(self, path: str, spec: str) -> str | None:
        dots = len(spec) - len(spec.lstrip("."))
        rest = spec[dots:]
        pkg = _py_module(path).split(".")
        if not path.endswith("__init__.py"):
            pkg = pkg[:-1]
        if dots - 1 > len(pkg):
            return None
        base = pkg[: len(pkg) - (dots - 1)]
        mod = ".".join(base + ([rest] if rest else []))
        return self.py_exact.get(mod)

    def py_submodule(self, path: str, name: str) -> str | None:
        if not path.endswith("__init__.py"):
            return None
        return self.py_exact.get(f"{_py_module(path)}.{name}")

    def ts_relative(self, path: str, spec: str) -> str | None:
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        stem = base
        for js, ts in ((".js", ".ts"), (".jsx", ".tsx"), (".mjs", ".mts"), (".cjs", ".cts")):
            if base.endswith(js):
                stem = base[: -len(js)]
                if base[: -len(js)] + ts in self.paths:
                    return base[: -len(js)] + ts
        exts = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
        for cand in (base, *(stem + e for e in exts), *(stem + "/index" + e for e in exts)):
            if cand in self.paths:
                return cand
        return None

    def bind(self, f: FileFacts, b: Binding) -> None:
        """Fill in target_path / external for one binding."""
        if f.lang == "python":
            if b.module.startswith("."):
                target = self.py_relative(f.path, b.module)
                if target and b.attr and b.attr != "*":
                    sub = self.py_submodule(target, b.attr)
                    if sub:  # `from . import core` binds the submodule itself
                        b.attr, target = None, sub
                b.target_path = target
            else:
                target = self.py_absolute(b.module)
                if target is None:
                    b.external = True
                    return
                if b.attr and b.attr != "*":
                    sub = self.py_submodule(target, b.attr)
                    if sub:
                        b.attr, target = None, sub
                b.target_path = target
        else:
            if b.module.startswith("."):
                b.target_path = self.ts_relative(f.path, b.module)
            else:
                b.external = True


# ---- symbol resolution -------------------------------------------------------------------

class _Resolver:
    def __init__(self, repo: str, facts: list[FileFacts], mods: _Modules):
        self.repo = repo
        self.mods = mods
        self.files = {f.path: f for f in facts}
        self.scopes: dict[str, dict[str, Sym]] = {f.path: {s.scope: s for s in f.symbols} for f in facts}
        self.by_name: dict[str, list[tuple[str, Sym]]] = {}
        self.bases: dict[tuple[str, str], list[Ref]] = {}
        self.var_types = {f.path: f.var_types for f in facts}
        self.var_ctors = {f.path: f.var_ctors for f in facts}
        self.var_binds = {f.path: f.var_binds for f in facts}
        for f in facts:
            for s in f.symbols:
                self.by_name.setdefault(s.name, []).append((f.path, s))
            for r in f.refs:
                if r.kind == "EXTENDS" and r.from_scope:
                    self.bases.setdefault((f.path, r.from_scope), []).append(r)

    def member(self, path: str, cls: str, name: str, depth: int = 0) -> tuple[str, Sym] | None:
        """`name` defined on class `cls` in `path`, or inherited from an in-repo base class."""
        hit = self.scopes[path].get(f"{cls}.{name}")
        if hit is not None or depth > 5:
            return (path, hit) if hit is not None else None
        for base in self.bases.get((path, cls), []):
            t = self.resolve(self.files[path], base)[0]
            if t["label"] == "Symbol":
                found = self.member(t["path"], t["scope"], name, depth + 1)
                if found is not None:
                    return found
        return None

    def lookup(self, path: str, scope: str, depth: int = 0) -> tuple[str, Sym] | dict | None:
        """Find `scope` as seen from file `path`, following imports and re-exports.
        Returns (path, Sym), an External row, or None."""
        if depth > 6 or path not in self.files:
            return None
        hit = self.scopes[path].get(scope)
        if hit is not None:
            return path, hit
        f = self.files[path]
        parts = scope.split(".")
        if parts[0] == "default" and f.default_export:
            return self.lookup(path, ".".join([f.default_export] + parts[1:]), depth + 1)
        if parts[0] in f.aliases:  # CommonJS `module.exports = {run: helper}`
            return self.lookup(path, ".".join([f.aliases[parts[0]]] + parts[1:]), depth + 1)
        for b in f.bindings:
            if b.local == parts[0]:
                return self.through(b, parts[1:], depth + 1)
        for b in f.bindings:
            if b.local == "*" and b.target_path:
                found = self.lookup(b.target_path, scope, depth + 1)
                if found is not None:
                    return found
        return None

    def through(self, b: Binding, rest: list[str], depth: int) -> tuple[str, Sym] | dict | None:
        if b.external:
            name = ".".join(([b.attr] if b.attr else []) + rest)
            return {"specifier": b.module, "name": name}
        if b.target_path is None:
            return None
        if b.cjs:  # `x = require(...)`: x is module.exports
            target = self.files.get(b.target_path)
            single = target.default_export if target is not None else None
            if not rest:
                return self.lookup(b.target_path, single, depth) if single else None
            found = self.lookup(b.target_path, ".".join(rest), depth)
            if found is None and single:
                found = self.lookup(b.target_path, ".".join([single] + rest), depth)
            return found
        if b.attr is None:  # module binding: walk submodules, then look inside
            target = b.target_path
            while rest and len(rest) > 1:
                sub = self.mods.py_submodule(target, rest[0])
                if sub is None:
                    break
                target, rest = sub, rest[1:]
            return self.lookup(target, ".".join(rest), depth) if rest else None
        return self.lookup(b.target_path, ".".join([b.attr] + rest), depth)

    def resolve(self, f: FileFacts, ref: Ref) -> tuple[dict, str, bool, float]:
        """-> (target node row with 'label', how, resolved, confidence)"""
        parts = ref.target.split(".")
        head = parts[0]
        if head == "<expr>":
            return self._unresolved(ref.target), "unresolved", False, 0.0
        if head in ("super()", "super") and ref.class_scope and len(parts) > 1:
            if len(parts) == 2:
                for base in self.bases.get((f.path, ref.class_scope), []):
                    t = self.resolve(f, base)[0]
                    found = self.member(t["path"], t["scope"], parts[1]) if t["label"] == "Symbol" else None
                    if found is not None:
                        return self._symbol(*found), "super", True, 0.9
            return self._unresolved(ref.target), "unresolved", False, 0.0
        if head in ("self", "cls", "this") and ref.class_scope:
            if len(parts) == 2:
                found = self.member(f.path, ref.class_scope, parts[1])
                if found is not None:
                    return self._symbol(*found), "self", True, 0.9
            return self._unresolved(ref.target), "unresolved", False, 0.0
        if len(parts) == 2 and ref.from_scope:
            typed = self._typed(f, ref, head, parts[1])
            if typed is not None:
                return typed
        # enclosing scopes, innermost first, then module level
        if ref.from_scope:
            scope_parts = ref.from_scope.split(".")
            for i in range(len(scope_parts), 0, -1):
                prefix = ".".join(scope_parts[:i])
                owner = self.scopes[f.path].get(prefix)
                if owner is not None and owner.kind == "class":
                    continue  # a class body does not make its names visible to its methods
                hit = self.scopes[f.path].get(f"{prefix}.{ref.target}")
                if hit is not None:
                    return self._symbol(f.path, hit), "local", True, 1.0
        hit = self.scopes[f.path].get(ref.target)
        if hit is not None:
            return self._symbol(f.path, hit), "local", True, 1.0
        for b in f.bindings:
            if b.local == head and not b.reexport:
                found = self.through(b, parts[1:], 0)
                if isinstance(found, dict):
                    return self._external(found["specifier"], found["name"]), "import", True, 1.0
                if found is not None:
                    return self._symbol(*found), "import", True, 1.0
                return self._unresolved(ref.target), "unresolved", False, 0.0
        if (f.lang == "python" and head in PY_BUILTINS) or (f.lang != "python" and head in TS_GLOBALS):
            return self._external("builtins" if f.lang == "python" else "global", ref.target), "builtin", True, 1.0
        # Last resort, bare names only: a receiver of unknown type (`rv.update`) proves nothing.
        cands = [(p, s) for p, s in self.by_name.get(head, [])
                 if len(parts) == 1 and s.kind in ("function", "class") and self._top_level(p, s)]
        if len(cands) == 1:
            return self._symbol(*cands[0]), "name", False, FLOOR
        return self._unresolved(ref.target), "unresolved", False, 0.0

    def _typed(self, f: FileFacts, ref: Ref, var: str, attr: str) -> tuple[dict, str, bool, float] | None:
        """`var.attr()` where `var`'s class is known from the nearest scope that binds it, this function first,
        then enclosing ones (closures: tools nested in `build(srv: Server)` calling `srv.rows`):
          - an explicit annotation (`srv: Server`, `s: Store = ...`): `via typed`;
          - else a single binding to a constructor call (`e = Engine()`, `const e = new Store()`), where the callee
            resolves to an in-repo class: `via ctor`. Bound twice or more, or to a factory function, says nothing.
        The nearest binding wins: an untyped local binding hides an annotated name in an enclosing function. The
        class name must itself resolve with proof (not the bare-name guess) to an in-repo class or interface that
        defines or inherits `attr`, or to an External (annotations only). Confidence 0.9, like `self.x`.
        Anything less returns None, and resolution carries on as before."""
        scope_parts = ref.from_scope.split(".")
        for i in range(len(scope_parts), 0, -1):
            prefix = ".".join(scope_parts[:i])
            owner = self.scopes[f.path].get(prefix)
            if owner is not None and owner.kind == "class":
                continue
            ty = self.var_types[f.path].get(prefix, {}).get(var)
            binds = self.var_binds[f.path].get(prefix, {}).get(var, 0)
            via = "typed"
            if ty is None:
                ctor = self.var_ctors[f.path].get(prefix, {}).get(var)
                if ctor is not None and binds == 1:
                    ty, via = ctor, "ctor"
                elif binds:
                    return None  # bound here without type information: hides any outer annotation
                else:
                    continue
            t, _, resolved, conf = self.resolve(f, Ref("CALLS", prefix, ty, ref.line, ref.class_scope))
            if not resolved or conf < 0.9:
                return None
            if t["label"] == "External":
                if via == "ctor":
                    return None  # a library call's result type isn't known from its name
                return self._external(t["specifier"], f"{t['name']}.{attr}"), via, True, 0.9
            kinds = ("class", "interface") if via == "typed" else ("class",)
            if t["label"] == "Symbol" and self.scopes[t["path"]][t["scope"]].kind in kinds:
                found = self.member(t["path"], t["scope"], attr)
                if found is not None:
                    return self._symbol(*found), via, True, 0.9
            return None
        return None

    def module_variable(self, f: FileFacts, ref: Ref) -> dict | None:
        """A READS ref's target, when the name read is a module-level variable: of this file, or imported from
        another in-repo file. None when any enclosing function binds the name (it's a local there), and for
        names that resolve to anything else (functions, classes, libraries)."""
        if ref.from_scope:
            parts = ref.from_scope.split(".")
            for i in range(len(parts), 0, -1):
                if self.var_binds[f.path].get(".".join(parts[:i]), {}).get(ref.target):
                    return None
        hit = self.scopes[f.path].get(ref.target)
        if hit is not None:
            return self._symbol(f.path, hit) if hit.kind == "variable" else None
        for b in f.bindings:
            if b.local == ref.target and not b.reexport and not b.external:
                found = self.through(b, [], 0)
                if isinstance(found, tuple) and found[1].kind == "variable":
                    return self._symbol(*found)
                return None
        return None

    def _top_level(self, path: str, s: Sym) -> bool:
        parent = self.scopes[path].get(s.parent) if s.parent else None
        return parent is None or parent.kind == "class"

    def _symbol(self, path: str, s: Sym) -> dict:
        return {"label": "Symbol", "id": symbol_id(self.repo, path, s.scope), "path": path, "scope": s.scope}

    def _external(self, specifier: str, name: str) -> dict:
        return {"label": "External", "id": external_id(specifier, name), "specifier": specifier, "name": name}

    def _unresolved(self, name: str) -> dict:
        return {"label": "Unresolved", "id": unresolved_id(self.repo, name), "name": name, "repo": self.repo}


# ---- whole repo --------------------------------------------------------------------------

def extract_repo(root: Path, repo: str, url: str = "", include: list[str] | None = None) -> Extraction:
    root = Path(root)
    top = (_git(root, "rev-parse", "--show-toplevel") or "").strip()
    # A folder inside some other repo (a test fixture) has no commit of its own.
    own_repo = bool(top) and Path(top).resolve() == root.resolve()
    head = (_git(root, "rev-parse", "HEAD") or "").strip() if own_repo else ""
    paths = list_files(root, include)
    # Stat before reading: if a file changes in between, the stored stat is older than the content and the
    # next freshness check re-reads it, instead of trusting a stat that postdates the bytes we parsed.
    stats = {p: (root / p).stat() for p in paths}
    facts = [FRONTENDS[Path(p).suffix](p, (root / p).read_bytes()) for p in paths]
    mods = _Modules(paths)
    for f in facts:
        for b in f.bindings:
            mods.bind(f, b)
    res = _Resolver(repo, facts, mods)

    ex = Extraction(
        repo={"id": repo, "url": url, "head_sha": head},
        snapshot={"id": f"{repo}@{head or 'worktree'}", "repo": repo, "commit": head,
                  "extractor_version": EXTRACTOR_VERSION, "hash_formula": HASH_FORMULA},
    )
    ex.broken = sorted(f.path for f in facts if f.parse_error)
    E = ex.edges
    for k in ("CONTAINS", "DEFINES", "OWNS", "CALLS", "IMPORTS", "EXTENDS", "IMPLEMENTS", "READS"):
        E[k] = []

    def add_target(t: dict) -> None:
        if t["label"] == "External":
            ex.externals.setdefault(t["id"], {"id": t["id"], "specifier": t["specifier"], "name": t["name"]})
        elif t["label"] == "Unresolved":
            ex.unresolved.setdefault(t["id"], {"id": t["id"], "name": t["name"], "repo": repo})

    for f in facts:
        fid = file_id(repo, f.path)
        st = stats[f.path]
        # mtime/size are tier 1 of the lazy freshness check (lessons.live): a stat that matches skips the read.
        ex.files.append({"id": fid, "repo": repo, "path": f.path, "lang": f.lang, "content_hash": f.content_hash,
                         "mtime_ns": st.st_mtime_ns, "size": st.st_size})
        E["CONTAINS"].append({"src": repo, "dst": fid, "key": edge_key("CONTAINS", repo, fid, f.path, 0)})
        for s in f.symbols:
            sid = symbol_id(repo, f.path, s.scope)
            ex.symbols.append({
                "id": sid, "repo": repo, "path": f.path, "fqn": f"{f.path}::{s.scope}", "scope": s.scope,
                "kind": s.kind, "name": s.name, "name_tokens": name_tokens(s.name),
                "scope_tokens": name_tokens(s.scope.split("#")[0]), "body_tokens": body_tokens(s.body), "doc": s.doc,
                "start_line": s.start_line, "end_line": s.end_line, "body_hash": s.body_hash,
                "shape_hash": shape_hash(s.body, s.name),
            })
            if s.kind != "variable":  # no embedding: retrieval is frozen, and searches are for code, not values
                ex.bodies[sid] = s.body
            E["DEFINES"].append({"src": fid, "dst": sid, "key": edge_key("DEFINES", fid, sid, f.path, s.start_line)})
            if s.parent is not None:
                pid = symbol_id(repo, f.path, s.parent)
                E["OWNS"].append({"src": pid, "dst": sid, "key": edge_key("OWNS", pid, sid, f.path, s.start_line)})
        for b in f.bindings:
            if b.external:
                t = {"label": "External", "id": external_id(b.module), "specifier": b.module, "name": ""}
            elif b.target_path:
                t = {"label": "File", "id": file_id(repo, b.target_path)}
            else:
                t = {"label": "Unresolved", "id": unresolved_id(repo, b.module), "name": b.module}
            add_target(t)
            E["IMPORTS"].append({
                "src": fid, "dst": t["id"], "key": edge_key("IMPORTS", fid, b.module, f.path, b.line),
                "target": b.module, "resolved": t["label"] != "Unresolved", "external": b.external,
                "file": f.path, "line": b.line,
            })
        for ref in f.refs:
            src = symbol_id(repo, f.path, ref.from_scope) if ref.from_scope else fid
            if ref.kind == "READS":
                t = res.module_variable(f, ref)
                if t is None:
                    continue  # a local, or a name that isn't a module-level variable: no edge, no Unresolved node
                E["READS"].append({"src": src, "dst": t["id"], "key": edge_key("READS", src, ref.target, f.path, ref.line),
                                   "target": ref.target, "resolved": True, "confidence": 1.0, "via": "read",
                                   "file": f.path, "line": ref.line})
                continue
            t, how, resolved, conf = res.resolve(f, ref)
            add_target(t)
            E[ref.kind].append({
                "src": src, "dst": t["id"], "key": edge_key(ref.kind, src, ref.target, f.path, ref.line),
                "target": ref.target, "resolved": resolved, "confidence": conf, "via": how,
                "file": f.path, "line": ref.line,
            })
    # One relationship per edge key: a repeated call on the same line is one citation.
    for k, rows in E.items():
        E[k] = list({r["key"]: r for r in rows}.values())
    return ex
