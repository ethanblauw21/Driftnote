from relatehack.hashing import body_hash, name_tokens, symbol_id

BODY = "def f(x):\n    return x + 1\n"


def test_body_hash_ignores_line_endings_indent_and_trailing_space():
    assert body_hash(BODY) == body_hash(BODY.replace("\n", "\r\n"))
    assert body_hash(BODY) == body_hash("".join("        " + ln + "\n" for ln in BODY.splitlines()))
    assert body_hash(BODY) == body_hash("\n\n" + BODY.replace("+ 1", "+ 1   ") + "\n\n")


def test_body_hash_changes_with_code():
    assert body_hash(BODY) != body_hash(BODY.replace("+ 1", "+ 2"))


def test_symbol_id_is_location_not_content():
    assert symbol_id("r", "a.py", "f") == symbol_id("r", "a.py", "f")
    assert symbol_id("r", "a.py", "f") != symbol_id("r", "b.py", "f")


def test_name_tokens_split_camel_and_snake():
    assert name_tokens("parseHTTPConfig_v2") == "parse http config v2"
    assert name_tokens("get_best_encoding") == "get best encoding"
