"""Python front-end: symbols, import bindings and raw references for one file."""

import tree_sitter_python
from tree_sitter import Language, Node, Parser

from ..hashing import body_hash, content_hash, normalize
from .model import Binding, FileFacts, Ref, Sym, simple_type

LANG = Language(tree_sitter_python.language())


def _text(node: Node) -> str:
    return node.text.decode("utf-8", "replace")


def _source(node: Node) -> str:
    # Prefix the first line's indentation so dedent sees the block as written.
    return " " * node.start_point[1] + _text(node)


def dotted(node: Node) -> str:
    """`a.b.c` -> "a.b.c"; anything that is not a plain name chain gets a "<expr>" head."""
    if node.type == "identifier":
        return _text(node)
    if node.type == "attribute":
        obj, attr = node.child_by_field_name("object"), node.child_by_field_name("attribute")
        return f"{dotted(obj)}.{_text(attr)}"
    if node.type == "call" and _text(node.child_by_field_name("function")) == "super":
        return "super()"
    return "<expr>"


def _docstring(body: Node | None) -> str:
    if body is None or not body.named_children:
        return ""
    first = body.named_children[0]
    if first.type == "expression_statement" and first.named_children and first.named_children[0].type == "string":
        s = first.named_children[0]
        content = [c for c in s.named_children if c.type == "string_content"]
        return normalize("".join(_text(c) for c in content))
    return ""


_PATTERNS = ("pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern", "parenthesized_expression",
             "expression_list", "tuple", "list")


def _targets(node: Node | None) -> list[str]:
    """Names a binding target binds: `x`, `a, b`, `(a, *rest)`. Attributes and subscripts bind no local name."""
    if node is None:
        return []
    if node.type == "identifier":
        return [_text(node)]
    if node.type in _PATTERNS:
        return [n for c in node.named_children for n in _targets(c)]
    return []


class _Walker:
    def __init__(self, path: str):
        self.facts = FileFacts(path=path, lang="python", content_hash="")
        self._seen: dict[str, int] = {}
        self._reads: list[tuple[str, str, int]] = []

    def _read(self, node: Node, scope: str | None) -> None:
        """An identifier read inside a function: a candidate READS ref, kept at the end of the file only if it
        names a module-level variable or an imported name (the resolver then keeps it only for variables)."""
        if scope not in self.facts.var_binds:
            return
        parent = node.parent
        if parent is not None:
            if parent.type == "call" and parent.child_by_field_name("function") == node:
                return  # a call, already a CALLS ref
            if parent.type == "attribute" and parent.child_by_field_name("attribute") == node:
                return  # `obj.NAME` is a member, not a module name
            if parent.type == "keyword_argument" and parent.child_by_field_name("name") == node:
                return
        self._reads.append((scope, _text(node), node.start_point[0] + 1))

    def _module_var(self, node: Node) -> None:
        """`NAME = ...` or `NAME: T = ...` at module level: a variable symbol, so lessons can anchor to it and
        edits to it seed the hook (found dogfooding: editing a query constant showed no lessons). Dunder names
        (`__all__`) are module protocol, not values a lesson is about."""
        left = node.child_by_field_name("left")
        if left is None or left.type != "identifier" or node.child_by_field_name("right") is None:
            return
        name = _text(left)
        if name.startswith("__") and name.endswith("__"):
            return
        src = _source(node)
        self.facts.symbols.append(Sym(
            scope=self._unique(name), kind="variable", name=name,
            start_line=node.start_point[0] + 1, end_line=node.end_point[0] + 1,
            body_hash=body_hash(src), doc="", body=normalize(src), parent=None,
        ))

    def _bind(self, scope: str | None, names: list[str], times: int = 1) -> None:
        if scope in self.facts.var_binds:
            b = self.facts.var_binds[scope]
            for n in names:
                b[n] = b.get(n, 0) + times

    def _unique(self, scope: str) -> str:
        n = self._seen.get(scope, 0) + 1
        self._seen[scope] = n
        return scope if n == 1 else f"{scope}#{n}"

    def walk(self, node: Node, scope: str | None, cls: str | None, in_class: bool) -> None:
        for child in node.named_children:
            self.visit(child, scope, cls, in_class)

    def visit(self, node: Node, scope: str | None, cls: str | None, in_class: bool) -> None:
        t = node.type
        if t == "identifier":
            self._read(node, scope)
            return
        if t == "assignment" and scope is None:
            self._module_var(node)
        if t == "decorated_definition":
            for dec in node.children_by_field_name("decorator") or [c for c in node.named_children if c.type == "decorator"]:
                expr = dec.named_children[0] if dec.named_children else None
                if expr is not None and expr.type in ("identifier", "attribute"):
                    self.facts.refs.append(Ref("CALLS", scope, dotted(expr), dec.start_point[0] + 1, cls))
                elif expr is not None:
                    self.visit(expr, scope, cls, in_class)
            self._define(node.child_by_field_name("definition"), node, scope, cls, in_class)
            return
        if t in ("function_definition", "class_definition"):
            self._define(node, node, scope, cls, in_class)
            return
        if t == "call":
            self.facts.refs.append(Ref("CALLS", scope, dotted(node.child_by_field_name("function")), node.start_point[0] + 1, cls))
        elif t == "assignment" and scope in self.facts.var_types:
            ann, left, right = (node.child_by_field_name(f) for f in ("type", "left", "right"))
            ty = simple_type(_text(ann)) if ann is not None else None
            if ty and left is not None and left.type == "identifier":  # `cur: Cursor = ...`
                self.facts.var_types[scope][_text(left)] = ty
            if right is not None or ann is None:  # a bare `x: T` annotation binds nothing
                self._bind(scope, _targets(left))
            if left is not None and left.type == "identifier" and right is not None and right.type == "call":
                fn = dotted(right.child_by_field_name("function"))  # `e = Engine()`: a candidate, checked later
                if not fn.startswith("<expr>"):
                    self.facts.var_ctors.setdefault(scope, {})[_text(left)] = fn
        elif t == "augmented_assignment":
            self._bind(scope, _targets(node.child_by_field_name("left")))
        elif t in ("for_statement", "for_in_clause"):
            self._bind(scope, _targets(node.child_by_field_name("left")))
        elif t == "named_expression":
            self._bind(scope, _targets(node.child_by_field_name("name")))
        elif t == "as_pattern":  # with ... as x, except E as e, case ... as x
            alias = node.child_by_field_name("alias")
            self._bind(scope, _targets(alias.named_children[0] if alias is not None and alias.named_children else alias))
        elif t in ("global_statement", "nonlocal_statement"):
            self._bind(scope, [_text(c) for c in node.named_children if c.type == "identifier"], times=2)
        elif t == "import_statement":
            self._import(node)
            return
        elif t == "import_from_statement":
            self._import_from(node)
            return
        self.walk(node, scope, cls, in_class)

    def _define(self, node: Node, outer: Node, scope: str | None, cls: str | None, in_class: bool) -> None:
        name = _text(node.child_by_field_name("name"))
        full = self._unique(f"{scope}.{name}" if scope else name)
        is_class = node.type == "class_definition"
        kind = "class" if is_class else ("method" if in_class else "function")
        body = node.child_by_field_name("body")
        src = _source(outer)
        self.facts.symbols.append(Sym(
            scope=full, kind=kind, name=name,
            start_line=outer.start_point[0] + 1, end_line=outer.end_point[0] + 1,
            body_hash=body_hash(src), doc=_docstring(body), body=normalize(src), parent=scope,
        ))
        if is_class:
            bases = node.child_by_field_name("superclasses")
            for b in bases.named_children if bases else []:
                if b.type == "subscript":  # Generic[T] / Base[T]: the base is the subscripted value
                    b = b.child_by_field_name("value")
                if b.type in ("identifier", "attribute") and _text(b) != "object":
                    self.facts.refs.append(Ref("EXTENDS", full, dotted(b), b.start_point[0] + 1, cls))
                elif b.type != "keyword_argument":
                    self.visit(b, scope, cls, in_class)
            self.walk(body, full, full, True)
        else:
            types = self.facts.var_types.setdefault(full, {})
            self.facts.var_binds.setdefault(full, {})
            for p in (node.child_by_field_name("parameters") or node).named_children:
                pn = p if p.type == "identifier" else (p.child_by_field_name("name") or next(
                    (c for c in p.named_children if c.type == "identifier"), None))
                if pn is not None and pn.type == "identifier":
                    self._bind(full, [_text(pn)])
                if p.type not in ("typed_parameter", "typed_default_parameter"):
                    continue
                pname = p.child_by_field_name("name") or next((c for c in p.named_children if c.type == "identifier"), None)
                ann = p.child_by_field_name("type")
                ty = simple_type(_text(ann)) if ann is not None else None
                if pname is not None and pname.type == "identifier" and ty:
                    types[_text(pname)] = ty
            for field in ("parameters", "return_type"):
                part = node.child_by_field_name(field)
                if part is not None:
                    self.visit(part, full, cls, False)
            self.walk(body, full, cls, False)

    def finish_reads(self) -> None:
        names = {s.name for s in self.facts.symbols if s.kind == "variable"} | {b.local for b in self.facts.bindings}
        seen = set()
        for scope, name, line in self._reads:
            if name in names and (scope, name, line) not in seen:
                seen.add((scope, name, line))
                self.facts.refs.append(Ref("READS", scope, name, line))

    def _import(self, node: Node) -> None:
        line = node.start_point[0] + 1
        for item in node.named_children:
            if item.type == "dotted_name":
                mod = _text(item)
                # `import a.b` binds `a`; the resolver walks the rest as submodules.
                self.facts.bindings.append(Binding(mod.split(".")[0], mod.split(".")[0], None, line))
                if "." in mod:
                    self.facts.bindings.append(Binding("", mod, None, line))
            elif item.type == "aliased_import":
                mod = _text(item.child_by_field_name("name"))
                self.facts.bindings.append(Binding(_text(item.child_by_field_name("alias")), mod, None, line))

    def _import_from(self, node: Node) -> None:
        line = node.start_point[0] + 1
        mod = _text(node.child_by_field_name("module_name"))
        names = node.children_by_field_name("name")
        if not names:
            if any(c.type == "wildcard_import" for c in node.named_children):
                self.facts.bindings.append(Binding("*", mod, "*", line))
            return
        for item in names:
            if item.type == "aliased_import":
                attr = _text(item.child_by_field_name("name"))
                local = _text(item.child_by_field_name("alias"))
            else:
                attr = local = _text(item)
            self.facts.bindings.append(Binding(local, mod, attr, line))


def extract(path: str, data: bytes) -> FileFacts:
    tree = Parser(LANG).parse(data)
    w = _Walker(path)
    w.facts.content_hash = content_hash(data)
    w.walk(tree.root_node, None, None, False)
    w.facts.parse_error = tree.root_node.has_error
    w.finish_reads()
    return w.facts
