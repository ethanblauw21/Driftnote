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


class _Walker:
    def __init__(self, path: str):
        self.facts = FileFacts(path=path, lang="python", content_hash="")
        self._seen: dict[str, int] = {}

    def _unique(self, scope: str) -> str:
        n = self._seen.get(scope, 0) + 1
        self._seen[scope] = n
        return scope if n == 1 else f"{scope}#{n}"

    def walk(self, node: Node, scope: str | None, cls: str | None, in_class: bool) -> None:
        for child in node.named_children:
            self.visit(child, scope, cls, in_class)

    def visit(self, node: Node, scope: str | None, cls: str | None, in_class: bool) -> None:
        t = node.type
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
        elif t == "assignment" and scope in self.facts.var_types:  # `cur: Cursor = ...` inside a function
            ann, left = node.child_by_field_name("type"), node.child_by_field_name("left")
            ty = simple_type(_text(ann)) if ann is not None else None
            if ty and left is not None and left.type == "identifier":
                self.facts.var_types[scope][_text(left)] = ty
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
            for p in (node.child_by_field_name("parameters") or node).named_children:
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
    return w.facts
