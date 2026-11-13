"""What a language front-end reports about one file, before cross-file resolution."""

from dataclasses import dataclass, field


@dataclass
class Sym:
    scope: str  # dotted path inside the file, e.g. "Command.invoke"; "#2" suffix on a repeated scope
    kind: str  # function | method | class | interface | type | enum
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


@dataclass
class Ref:
    kind: str  # CALLS | EXTENDS | IMPLEMENTS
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
    parse_error: bool = False  # tree-sitter recovered from a syntax error: symbols after it may be missing
