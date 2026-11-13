"""TypeScript and JavaScript front-end (.ts .tsx .mts .cts / .js .jsx .mjs .cjs): symbols, import bindings and
raw references. JavaScript uses the tree-sitter-javascript grammar (which the TypeScript one extends, so node types
match) plus what JS code relies on instead of annotations: CommonJS `require` / `module.exports`, and JSDoc
`@param {Type} name` as an explicit parameter type."""

import re

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from ..hashing import body_hash, content_hash, normalize
from .model import Binding, FileFacts, Ref, Sym, simple_type

TS = Language(tree_sitter_typescript.language_typescript())
TSX = Language(tree_sitter_typescript.language_tsx())
JS = Language(tree_sitter_javascript.language())
JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs")
_JSDOC_PARAM = re.compile(r"@param\s*\{([^}]*)\}\s*\[?([A-Za-z_$][\w$]*)")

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


def _jsdoc_params(node: Node) -> dict[str, str]:
    """`@param {Server} srv` lines in the JSDoc above a declaration -> {"srv": "Server"} (simple class names)."""
    anchor = node
    while anchor.parent is not None and anchor.parent.type in ("export_statement", "variable_declarator",
                                                                "lexical_declaration", "variable_declaration"):
        anchor = anchor.parent
    prev = anchor.prev_named_sibling
    if prev is None or prev.type != "comment" or prev.end_point[0] < anchor.start_point[0] - 1:
        return {}
    raw = _text(prev)
    if not raw.startswith("/**"):
        return {}
    out = {}
    for ty, name in _JSDOC_PARAM.findall(raw):
        st = simple_type(ty.strip().lstrip("!?").rstrip("="))
        if st:
            out[name] = st
    return out


def _require_spec(node: Node | None) -> str | None:
    """`require('x')` with a single string literal -> 'x'."""
    if node is None or node.type != "call_expression":
        return None
    fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
    if fn is None or fn.type != "identifier" or _text(fn) != "require" or args is None:
        return None
    a = args.named_children
    if len(a) != 1 or a[0].type != "string":
        return None
    frag = [c for c in a[0].named_children if c.type == "string_fragment"]
    return _text(frag[0]) if frag else None


def _exports_target(left: Node | None) -> str | None:
    """'' for `module.exports`, 'name' for `module.exports.name` / `exports.name`, else None."""
    if left is None or left.type != "member_expression":
        return None
    d = dotted(left)
    if d == "module.exports":
        return ""
    for pre in ("module.exports.", "exports."):
        if d.startswith(pre) and "." not in d[len(pre):]:
            return d[len(pre):]
    return None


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
    def __init__(self, path: str, lang: str = "typescript"):
        self.js = lang == "javascript"
        self.facts = FileFacts(path=path, lang=lang, content_hash="")
        self._seen: dict[str, int] = {}
        self._reads: list[tuple[str, str, int]] = []
        self._anon = 0  # depth inside anonymous functions at module level (callbacks): not module scope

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

    def _require(self, name: Node | None, value: Node | None, line: int) -> bool:
        """Top-level `const x = require('m')`, `const {a, b: c} = require('m')`, `const y = require('m').k`
        -> import bindings. True when handled (the declarator is an import, not a module variable)."""
        attr = None
        if value is not None and value.type == "member_expression" and _require_spec(value.child_by_field_name("object")):
            attr = _text(value.child_by_field_name("property"))
            value = value.child_by_field_name("object")
        spec = _require_spec(value)
        if spec is None or name is None:
            return False
        if name.type == "identifier":
            self.facts.bindings.append(Binding(_text(name), spec, attr, line, cjs=attr is None))
        elif name.type == "object_pattern" and attr is None:
            for c in name.named_children:
                if c.type == "shorthand_property_identifier_pattern":
                    self.facts.bindings.append(Binding(_text(c), spec, _text(c), line))
                elif c.type == "pair_pattern":
                    k, v = c.child_by_field_name("key"), c.child_by_field_name("value")
                    if k is not None and v is not None and v.type == "identifier":
                        self.facts.bindings.append(Binding(_text(v), spec, _text(k), line))
        else:
            self.facts.bindings.append(Binding("", spec, None, line))  # still an import of the file
        return True

    def _exports(self, node: Node) -> bool:
        """`module.exports = ...`, `module.exports.k = ...`, `exports.k = ...` at module level."""
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        key = _exports_target(left)
        if key is None or right is None:
            return False
        if key == "":  # module.exports = <value>
            if right.type == "identifier":
                self.facts.default_export = _text(right)
            elif right.type in _FUNC_VALUES or right.type == "class":
                nm = right.child_by_field_name("name")
                n = _text(nm) if nm is not None else "default"
                self._define(right, node.parent or node, n, "class" if right.type == "class" else "function", None,
                             None)
                self.facts.default_export = n
            elif right.type == "object":
                for c in right.named_children:
                    if c.type == "pair":
                        k, v = c.child_by_field_name("key"), c.child_by_field_name("value")
                        if k is None or v is None:
                            continue
                        if v.type == "identifier" and _text(v) != _text(k):
                            self.facts.aliases[_text(k)] = _text(v)
                        elif v.type in _FUNC_VALUES:
                            self._define(v, c, _text(k), "function", None, None)
                        else:
                            self.visit(v, None, None)
                    elif c.type != "shorthand_property_identifier":
                        self.visit(c, None, None)
            else:
                self.visit(right, None, None)
            return True
        if right.type in _FUNC_VALUES or right.type == "class":
            self._define(right, node.parent or node, key, "class" if right.type == "class" else "function", None,
                         None)
        elif right.type == "identifier":
            if _text(right) != key:
                self.facts.aliases[key] = _text(right)
        else:
            self.visit(right, None, None)
        return True

    def _member_function(self, node: Node) -> bool:
        """Top-level `res.send = function send() {}` and `Foo.prototype.bar = function () {}`: a function symbol
        named by the assignment target. With `prototype` it's a method of Foo (so `this.bar()` in Foo's other
        methods resolves) when Foo is defined in this file."""
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is None or right is None or left.type != "member_expression" or right.type not in _FUNC_VALUES:
            return False
        parts = dotted(left).split(".")
        if "<expr>" in parts or parts[0] in ("this", "module", "exports") or len(parts) < 2:
            return False
        if "prototype" in parts:
            i = parts.index("prototype")
            owner, rest = ".".join(parts[:i]), parts[i + 1:]
            if len(rest) != 1:
                return False
            if any(s.scope == owner for s in self.facts.symbols):
                self._define(right, node.parent or node, rest[0], "method", owner, owner)
                return True
            parts = parts[:i] + rest
        prefix = ".".join(parts[:-1])
        i = len(self.facts.symbols)
        self._define(right, node.parent or node, parts[-1], "function", prefix, None)
        if not any(s.scope == prefix for s in self.facts.symbols[:i]):
            self.facts.symbols[i].parent = None  # `res` isn't a symbol here: no OWNS edge to nothing
        return True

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
        if t in ("public_field_definition", "field_definition"):
            value = node.child_by_field_name("value")
            fname = node.child_by_field_name("name") or node.child_by_field_name("property")
            if value is not None and fname is not None and value.type in _FUNC_VALUES:
                self._define(value, node, _text(fname), "method", scope, cls)
                return
        if t == "variable_declarator":
            value = node.child_by_field_name("value")
            name = node.child_by_field_name("name")
            if scope is None and self._require(name, value, node.start_point[0] + 1):
                return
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
            if scope is None and not self._anon and value is not None and name is not None and name.type == "identifier":
                self._module_var(node, name, value)
        if t == "assignment_expression" and scope is None and not self._anon:
            if self._exports(node) or self._member_function(node):
                return
        if t in _FUNC_VALUES and scope is None:  # anonymous callback at module level, e.g. describe(() => ...)
            self._anon += 1
            try:
                self.walk(node, scope, cls)
            finally:
                self._anon -= 1
            return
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
                    if clause.type not in ("extends_clause", "implements_clause"):  # JS: `extends <expr>`
                        target = dotted(clause)
                        if target == "<expr>":
                            self.visit(clause, scope, cls)
                        else:
                            self.facts.refs.append(Ref("EXTENDS", full, target, clause.start_point[0] + 1, cls))
                        continue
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
            if self.js:
                types.update(_jsdoc_params(outer))
            for p in params.named_children if params is not None else []:
                if p.type not in ("required_parameter", "optional_parameter"):
                    if self.js and p.type != "comment":  # JS: bare identifier / pattern / default / rest
                        self._bind(full, _targets(p))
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
    is_js = path.endswith(JS_SUFFIXES)
    lang = JS if is_js else TSX if path.endswith(".tsx") else TS
    tree = Parser(lang).parse(data)
    w = _Walker(path, "javascript" if is_js else "typescript")
    w.facts.content_hash = content_hash(data)
    w.walk(tree.root_node, None, None)
    w.facts.parse_error = tree.root_node.has_error
    w.finish_reads()
    return w.facts
