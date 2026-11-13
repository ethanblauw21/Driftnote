"""What a language front-end reports about one file, before cross-file resolution."""

import re
from dataclasses import dataclass, field

_NULLISH = ("None", "null", "undefined")
_DOTTED = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")


def simple_type(text: str) -> str | None:
    """An annotation reduced to one class name, or None when it isn't one. `Server`, `'Server'`, `Server | None`,
    `Optional[Server]`, `?: Server | undefined` and `Store<T>` give `Server`/`Store`; unions of two real types,
    callables and object or tuple types give None. Only annotations the code states are used; nothing is
    inferred (see docs/decisions.md, typed receivers)."""
    s = text.strip().lstrip(":").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        s = s[1:-1].strip()
    m = re.fullmatch(r"Optional\[(.+)\]", s)
    if m:
        s = m.group(1).strip()
    parts = [p.strip() for p in s.split("|")]
    parts = [p for p in parts if p not in _NULLISH]
    if len(parts) != 1:
        return None
    s = re.sub(r"\s*[\[<].*[\]>]$", "", parts[0])  # generic arguments: Base[T], Store<T>
    return s if _DOTTED.fullmatch(s) else None


@dataclass
class Sym:
    scope: str  # dotted path inside the file, e.g. "Command.invoke"; "#2" suffix on a repeated scope
    kind: str  # function | method | class | interface | type | enum | variable (module-level, not a function)
    name: str
    start_line: int  # 1-based, inclusive
    end_line: int
    body_hash: str
    doc: str = ""
    body: str = ""  # normalized source, kept for embedding; not stored as a property
    parent: str | None = None  # scope of the owning symbol


@dataclass
class Binding:
    """A name an import (or re-export) brings into a file's namespace."""

    local: str  # name as used in this file; "*" for a star re-export
    module: str  # raw specifier as written
    attr: str | None  # imported member; None when the local name is the module itself
    line: int
    target_path: str | None = None  # in-repo file the specifier resolves to
    external: bool = False  # specifier is a dependency, not a repo file
    reexport: bool = False  # TS `export ... from`; not an import of this file's own use
    cjs: bool = False  # `x = require(...)`: x is module.exports, the module's single value if it assigns one


@dataclass
class Ref:
    kind: str  # CALLS | EXTENDS | IMPLEMENTS | READS (a function reading a module-level variable)
    from_scope: str | None  # None = file / module level
    target: str  # raw dotted name as written, e.g. "self.parse_args", "click.echo"
    line: int
    class_scope: str | None = None  # enclosing class, for self./this. resolution


@dataclass
class FileFacts:
    path: str
    lang: str
    content_hash: str
    symbols: list[Sym] = field(default_factory=list)
    bindings: list[Binding] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    default_export: str | None = None  # TS: scope of the `export default` symbol
    aliases: dict[str, str] = field(default_factory=dict)  # CommonJS `exports = {run: helper}`: run -> helper
    parse_error: bool = False  # tree-sitter recovered from a syntax error: symbols after it may be missing
    # function scope -> {parameter or local variable: annotated class name}, from explicit annotations only
    var_types: dict[str, dict[str, str]] = field(default_factory=dict)
    # function scope -> {local variable: raw callee of `x = Cls(...)` / `x = new Cls()`}; the resolver uses it
    # only when the variable is bound exactly once in that scope and the callee is an in-repo class
    var_ctors: dict[str, dict[str, str]] = field(default_factory=dict)
    # function scope -> {name: times bound there (parameters, assignments, loop targets, ...)}; a binding with no
    # type information hides an annotated name of the same spelling in an enclosing function
    var_binds: dict[str, dict[str, int]] = field(default_factory=dict)
