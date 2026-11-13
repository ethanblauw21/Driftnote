"""Constraints and indexes. Applied before any MERGE (an index made loads ~30x faster in the trial)."""

# Every code element carries the :Code super-label, so edges can MATCH endpoints by id without
# knowing whether the target is a Symbol, File, External or Unresolved node.
DDL = [
    "CREATE CONSTRAINT code_id IF NOT EXISTS FOR (n:Code) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT repo_id IF NOT EXISTS FOR (n:Repo) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT snapshot_id IF NOT EXISTS FOR (n:Snapshot) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT lesson_id IF NOT EXISTS FOR (n:Lesson) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT session_id IF NOT EXISTS FOR (n:Session) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT toolcall_id IF NOT EXISTS FOR (n:ToolCall) REQUIRE n.id IS UNIQUE",
    # Anchors are not :Code, so the ingest sweep never deletes them; see docs/lessons-design.md.
    "CREATE CONSTRAINT anchor_id IF NOT EXISTS FOR (n:Anchor) REQUIRE n.id IS UNIQUE",
    "CREATE INDEX anchor_repo IF NOT EXISTS FOR (n:Anchor) ON (n.repo)",
    "CREATE INDEX lesson_state IF NOT EXISTS FOR (n:Lesson) ON (n.state)",
    "CREATE INDEX code_repo IF NOT EXISTS FOR (n:Code) ON (n.repo)",
    "CREATE INDEX file_path IF NOT EXISTS FOR (n:File) ON (n.path)",
    "CREATE INDEX symbol_name IF NOT EXISTS FOR (n:Symbol) ON (n.name)",
    "CREATE INDEX symbol_path IF NOT EXISTS FOR (n:Symbol) ON (n.path)",
    "CREATE INDEX symbol_body_hash IF NOT EXISTS FOR (n:Symbol) ON (n.body_hash)",
    # Lexical arm: Relate's analyzer does not split camelCase, so index the pre-split tokens.
    "CREATE FULLTEXT INDEX symbol_lexical IF NOT EXISTS FOR (n:Symbol) ON EACH [n.name_tokens, n.scope_tokens, n.doc, n.body_tokens]",
]

NODE_LABELS = ("File", "Symbol", "External", "Unresolved")
CODE_RELS = ("DEFINES", "OWNS", "CALLS", "IMPORTS", "EXTENDS", "IMPLEMENTS", "READS")


def apply(cur) -> None:
    for stmt in DDL:
        cur.execute(stmt)
