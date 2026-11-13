"""Content hashes and identifiers.

Hashes ignore everything that is not the code itself: line endings, trailing whitespace,
common indentation and position in the file. A symbol that moves down a file, or into a
deeper block, keeps its body_hash. Ids are derived from location (path + scope), never from
content, so an edited symbol keeps its id and its body_hash changes instead.
"""

import hashlib
import re
import textwrap

HASH_FORMULA = "sha256(dedent(rstrip_lines(lf(text))))[:32]/v1"


def normalize(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in text.split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return textwrap.dedent("\n".join(lines))


def _h(*parts: str, n: int = 32) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:n]


def body_hash(text: str) -> str:
    return _h(normalize(text))


def shape_hash(text: str, name: str) -> str:
    """body_hash with the symbol's own name masked at its first occurrence (the `def`/`class`/`function` line,
    after any decorators), so a pure rename keeps its shape. Used to propose re-anchoring a lesson whose
    function was renamed: body_hash includes the definition line, so it always changes on a rename."""
    text = normalize(text)
    if name:
        text = re.sub(rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])", "\0", text, count=1)
    return _h(text)


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()[:32]


def file_id(repo: str, path: str) -> str:
    return f"{repo}:{path}"


def symbol_id(repo: str, path: str, scope: str) -> str:
    return "sym:" + _h(repo, path, scope, n=24)


def external_id(specifier: str, name: str = "") -> str:
    return f"ext:{specifier}#{name}" if name else f"ext:{specifier}"


def unresolved_id(repo: str, name: str) -> str:
    return f"unres:{repo}:{name}"


def edge_key(kind: str, src: str, target: str, path: str, line: int) -> str:
    return _h(kind, src, target, path, str(line), n=24)


_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+\d*|[A-Z]+\d*|\d+")


_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def body_tokens(body: str, limit: int = 400) -> str:
    """Distinct split identifier tokens of a symbol's source, first-seen order, for the lexical arm.
    Strings and comments are included on purpose: they carry event names and error text."""
    seen: dict[str, None] = {}
    for ident in _IDENT.findall(body):
        for t in name_tokens(ident).split():
            if len(t) > 1:
                seen.setdefault(t, None)
                if len(seen) >= limit:
                    return " ".join(seen)
    return " ".join(seen)


def name_tokens(name: str) -> str:
    """'parseHTTPConfig_v2' -> 'parse http config v2'. Relate's fulltext analyzer does not split
    camelCase (measured 2026-11-12), so the lexical arm indexes this pre-split form."""
    return " ".join(t.lower() for t in _CAMEL.findall(name))
