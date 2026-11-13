"""TypeScript front-end (.ts, .tsx, .mts, .cts): symbols, import bindings and raw references."""

import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from ..hashing import body_hash, content_hash, normalize
from .model import Binding, FileFacts, Ref, Sym, simple_type

TS = Language(tree_sitter_typescript.language_typescript())
TSX = Language(tree_sitter_typescript.language_tsx())

_DECL_KIND = {
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
}
_FUNC_VALUES = ("arrow_function", "function_expression", "function", "generator_function")


def _text(node: Node) -> str:
    return node.text.decode("utf-8", "replace")


def _source(node: Node) -> str:
    return " " * node.start_point[1] + _text(node)


def dotted(node: Node) -> str:
    if node.type in ("identifier", "property_identifier", "type_identifier"):
        return _text(node)
    if node.type in ("this", "super"):
        return node.type
    if node.type == "member_expression":
        return f"{dotted(node.child_by_field_name('object'))}.{_text(node.child_by_field_name('property'))}"
    if node.type == "nested_type_identifier":
        return _text(node).replace(" ", "")
    if node.type == "generic_type":
        return dotted(node.named_children[0])
    return "<expr>"


def _jsdoc(node: Node) -> str:
    """The /** */ block directly above a declaration (or above its `export` wrapper)."""
    anchor = node.parent if node.parent is not None and node.parent.type == "export_statement" else node
    prev = anchor.prev_named_sibling
    if prev is None or prev.type != "comment" or prev.end_point[0] < anchor.start_point[0] - 1:
        return ""
    raw = _text(prev)
    if not raw.startswith("/**"):
        return ""
    lines = [ln.strip().lstrip("*").strip() for ln in raw[3:-2].splitlines()]
    return normalize("\n".join(lines))


def _specifier(node: Node) -> str:
    src = node.child_by_field_name("source")
    frag = [c for c in src.named_children if c.type == "string_fragment"] if src is not None else []
    return _text(frag[0]) if frag else ""


def _targets(node: Node | None) -> list[str]:
    """Names a binding target binds: `x`, `{a, b: c}`, `[a, ...rest]`. Member expressions bind no local name."""
    if node is None:
        return []
    if node.type in ("identifier", "shorthand_property_identifier_pattern"):
        return [_text(node)]
    if node.type in ("object_pattern", "array_pattern", "rest_pattern", "assignment_pattern", "pair_pattern",
                     "object_assignment_pattern"):
        kids = node.named_children
        if node.type == "pair_pattern":
            kids = [node.child_by_field_name("value")]
        elif node.type in ("assignment_pattern", "object_assignment_pattern"):
            kids = [node.child_by_field_name("left")]
        return [n for c in kids if c is not None for n in _targets(c)]
    return []


class _Walker:
    def __init__(self, path: str):
        self.facts = FileFacts(path=path, lang="typescript", content_hash="")
        self._seen: dict[str, int] = {}
        self._reads: list[tuple[str, str, int]] = []

    def _read(self, node: Node, scope: str | None) -> None:
        """An identifier read inside a function: a candidate READS ref (see the Python front-end)."""
        if scope not in self.facts.var_binds:
            return
        parent = node.parent
        if parent is not None:
            if parent.type == "call_expression" and parent.child_by_field_name("function") == node:
                return
            if parent.type == "new_expression" and parent.child_by_field_name("constructor") == node:
                return
        self._reads.append((scope, _text(node), node.start_point[0] + 1))

    def finish_reads(self) -> None:
        names = {s.name for s in self.facts.symbols if s.kind == "variable"} | {b.local for b in self.facts.bindings}
        seen = set()
        for scope, name, line in self._reads:
            if name in names and (scope, name, line) not in seen:
                seen.add((scope, name, line))
                self.facts.refs.append(Ref("READS", scope, name, line))

    def _module_var(self, node: Node, name: Node, value: Node) -> None:
        """`const NAME = ...` at module level, not a function (functions are already symbols)."""
        decl = node.parent if node.parent is not None and len(node.parent.named_children) == 1 else node
        if decl.parent is not None and decl.parent.type == "export_statement":
            decl = decl.parent
        src = _source(decl)
        self.facts.symbols.append(Sym(
            scope=self._unique(_text(name)), kind="variable", name=_text(name),
            start_line=decl.start_point[0] + 1, end_line=decl.end_point[0] + 1,
            body_hash=body_hash(src), doc=_jsdoc(decl if decl.type != "export_statement" else decl.named_children[0]),
            body=normalize(src), parent=None,
        ))

    def _bind(self, scope: str | None, names: list[str]) -> None:
        if scope in self.facts.var_binds:
            b = self.facts.var_binds[scope]
            for n in names:
                b[n] = b.get(n, 0) + 1

    def _unique(self, scope: str) -> str:
        n = self._seen.get(scope, 0) + 1
        self._seen[scope] = n
        return scope if n == 1 else f"{scope}#{n}"

    def walk(self, node: Node, scope: str | None, cls: str | None) -> None:
        for child in node.named_children:
            self.visit(child, scope, cls)

    def visit(self, node: Node, scope: str | None, cls: str | None) -> None:
        t = node.type
        if t in ("identifier", "shorthand_property_identifier"):
            self._read(node, scope)
            return
        if t in _DECL_KIND and node.child_by_field_name("name") is not None:
            self._define(node, node, _text(node.child_by_field_name("name")), _DECL_KIND[t], scope, cls)
            return
        if t == "method_definition":
            self._define(node, node, _text(node.child_by_field_name("name")), "method", scope, cls)
            return
        if t == "public_field_definition":
            value = node.child_by_field_name("value")
            if value is not None and value.type in _FUNC_VALUES:
                self._define(value, node, _text(node.child_by_field_name("name")), "method", scope, cls)
                return
        if t == "variable_declarator":
            value = node.child_by_field_name("value")
            name = node.child_by_field_name("name")
            ann = node.child_by_field_name("type")
            if ann is not None and name is not None and name.type == "identifier" and scope in self.facts.var_types:
                ty = simple_type(_text(ann))  # `const s: Server = ...` inside a function
                if ty:
                    self.facts.var_types[scope][_text(name)] = ty
            self._bind(scope, _targets(name))
            if (name is not None and name.type == "identifier" and value is not None and value.type == "new_expression"
                    and scope in self.facts.var_binds):
                ctor = dotted(value.child_by_field_name("constructor"))  # `const e = new Store()`
                if ctor != "<expr>":
                    self.facts.var_ctors.setdefault(scope, {})[_text(name)] = ctor
            if value is not None and name is not None and name.type == "identifier" and value.type in _FUNC_VALUES:
                decl = node.parent if node.parent is not None and len(node.parent.named_children) == 1 else node
                self._define(value, decl, _text(name), "function", scope, cls)
                return
            if scope is None and value is not None and name is not None and name.type == "identifier":
                self._module_var(node, name, value)
        if t in ("assignment_expression", "augmented_assignment_expression"):
            left = node.child_by_field_name("left")
            self._bind(scope, _targets(left))
            right = node.child_by_field_name("right")
            if (t == "assignment_expression" and left is not None and left.type == "identifier" and right is not None
                    and right.type == "new_expression" and scope in self.facts.var_binds):
                ctor = dotted(right.child_by_field_name("constructor"))
                if ctor != "<expr>":
                    self.facts.var_ctors.setdefault(scope, {})[_text(left)] = ctor
        elif t == "update_expression":
            self._bind(scope, _targets(node.child_by_field_name("argument")))
        elif t in ("for_in_statement",):
            self._bind(scope, _targets(node.child_by_field_name("left")))
        elif t == "catch_clause":
            self._bind(scope, _targets(node.child_by_field_name("parameter")))
        if t == "import_statement":
            self._import(node)
            return
        if t == "export_statement":
            self._export(node, scope, cls)
            return
        if t == "call_expression":
            fn = node.child_by_field_name("function")
            if fn is not None and fn.type not in ("super", "import"):
                self.facts.refs.append(Ref("CALLS", scope, dotted(fn), node.start_point[0] + 1, cls))
        elif t == "new_expression":
            ctor = node.child_by_field_name("constructor")
            if ctor is not None:
                self.facts.refs.append(Ref("CALLS", scope, dotted(ctor), node.start_point[0] + 1, cls))
        elif t in ("function_signature", "abstract_method_signature", "comment"):
            return  # bodiless overload / declaration; not a symbol
        self.walk(node, scope, cls)

    def _define(self, node: Node, outer: Node, name: str, kind: str, scope: str | None, cls: str | None) -> None:
        full = self._unique(f"{scope}.{name}" if scope else name)
        decl = outer.parent if outer.parent is not None and outer.parent.type == "export_statement" else outer
        src = _source(outer)
        self.facts.symbols.append(Sym(
            scope=full, kind=kind, name=name,
            start_line=outer.start_point[0] + 1, end_line=outer.end_point[0] + 1,
            body_hash=body_hash(src), doc=_jsdoc(outer), body=normalize(src), parent=scope,
        ))
        if decl.type == "export_statement" and any(c.type == "default" for c in decl.children):
            self.facts.default_export = full
        if kind == "class":
            for heritage in (c for c in node.named_children if c.type == "class_heritage"):
                for clause in heritage.named_children:
                    rel = "EXTENDS" if clause.type == "extends_clause" else "IMPLEMENTS"
                    for b in clause.named_children:
                        if b.type == "type_arguments":
                            continue
                        target = dotted(b)
                        if target == "<expr>":
                            self.visit(b, scope, cls)
                        else:
                            self.facts.refs.append(Ref(rel, full, target, b.start_point[0] + 1, cls))
            self.walk(node.child_by_field_name("body"), full, full)
        elif kind == "interface":
            for clause in (c for c in node.named_children if c.type == "extends_type_clause"):
                for b in clause.named_children:
                    self.facts.refs.append(Ref("EXTENDS", full, dotted(b), b.start_point[0] + 1, cls))
        elif kind in ("function", "method"):
            body = node.child_by_field_name("body")
            params = node.child_by_field_name("parameters")
            types = self.facts.var_types.setdefault(full, {})
            self.facts.var_binds.setdefault(full, {})
            for p in params.named_children if params is not None else []:
                if p.type not in ("required_parameter", "optional_parameter"):
                    continue
                pat = p.child_by_field_name("pattern") or (p.named_children[0] if p.named_children else None)
                self._bind(full, _targets(pat))
                ann = p.child_by_field_name("type")
                ty = simple_type(_text(ann)) if ann is not None else None
                if pat is not None and pat.type == "identifier" and ty:
                    types[_text(pat)] = ty
            if params is not None:  # default values can call things
                self.walk(params, full, cls)
            if body is not None and body.type == "statement_block":
                self.walk(body, full, cls)
            elif body is not None:  # expression-bodied arrow function
                self.visit(body, full, cls)

    def _import(self, node: Node) -> None:
        line = node.start_point[0] + 1
        spec = _specifier(node)
        clause = next((c for c in node.named_children if c.type == "import_clause"), None)
        if clause is None:  # side-effect import: `import './polyfill'`
            self.facts.bindings.append(Binding("", spec, None, line))
            return
        for part in clause.named_children:
            if part.type == "identifier":
                self.facts.bindings.append(Binding(_text(part), spec, "default", line))
            elif part.type == "namespace_import":
                ident = next(c for c in part.named_children if c.type == "identifier")
                self.facts.bindings.append(Binding(_text(ident), spec, None, line))
            elif part.type == "named_imports":
                for s in part.named_children:
                    if s.type != "import_specifier":
                        continue
                    name = _text(s.child_by_field_name("name"))
                    alias = s.child_by_field_name("alias")
                    self.facts.bindings.append(Binding(_text(alias) if alias else name, spec, name, line))

    def _export(self, node: Node, scope: str | None, cls: str | None) -> None:
        line = node.start_point[0] + 1
        if node.child_by_field_name("source") is not None:  # `export ... from '...'`
            spec = _specifier(node)
            clause = next((c for c in node.named_children if c.type == "export_clause"), None)
            if clause is None:
                ns = next((c for c in node.named_children if c.type == "namespace_export"), None)
                if ns is not None:  # export * as ns from
                    ident = ns.named_children[0]
                    self.facts.bindings.append(Binding(_text(ident), spec, None, line, reexport=True))
                else:
                    self.facts.bindings.append(Binding("*", spec, "*", line, reexport=True))
                return
            for s in clause.named_children:
                if s.type != "export_specifier":
                    continue
                name = _text(s.child_by_field_name("name"))
                alias = s.child_by_field_name("alias")
                self.facts.bindings.append(Binding(_text(alias) if alias else name, spec, name, line, reexport=True))
            return
        value = node.child_by_field_name("value")
        if value is not None and value.type == "identifier":  # `export default createStore;`
            self.facts.default_export = _text(value)
            return
        self.walk(node, scope, cls)


def extract(path: str, data: bytes) -> FileFacts:
    lang = TSX if path.endswith(".tsx") else TS
    tree = Parser(lang).parse(data)
    w = _Walker(path)
    w.facts.content_hash = content_hash(data)
    w.walk(tree.root_node, None, None)
    w.facts.parse_error = tree.root_node.has_error
    w.finish_reads()
    return w.facts
