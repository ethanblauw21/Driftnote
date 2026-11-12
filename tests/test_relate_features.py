"""Relate 1.0.1 Cypher behaviour that docs/lessons-design.md depends on.

If a Relate upgrade breaks one of these, the lessons queries need a fallback before the pin moves.
"""

import pytest

from relatehack import env


@pytest.fixture
def cur(tmp_path):
    con = env.connect(str(tmp_path / "f.rl"))
    c = con.cursor()
    # a -> b (proven) -> c (0.5 guess); a, b, c all call hub h; k OWNS a; file f defines a, b, c.
    c.execute("""CREATE (a:Code:Symbol {id:'a', body_hash:'h1', start_line:1, end_line:5}),
                        (b:Code:Symbol {id:'b', body_hash:'h2', start_line:6, end_line:9}),
                        (c:Code:Symbol {id:'c', body_hash:'h3', start_line:10, end_line:12}),
                        (h:Code:Symbol {id:'h'}), (k:Code:Symbol {id:'k'}), (f:Code:File {id:'f', path:'x.py'}),
                        (a)-[:CALLS {confidence:1.0}]->(b), (b)-[:CALLS {confidence:0.5}]->(c),
                        (a)-[:CALLS {confidence:1.0}]->(h), (b)-[:CALLS {confidence:1.0}]->(h),
                        (c)-[:CALLS {confidence:1.0}]->(h), (k)-[:OWNS]->(a),
                        (f)-[:DEFINES]->(a), (f)-[:DEFINES]->(b), (f)-[:DEFINES]->(c)""")
    con.commit()
    yield c


def rows(cur, q, p=None):
    cur.execute(q, p or {})
    return cur.fetchall()


def test_zero_length_var_path_includes_start(cur):
    got = rows(cur, "MATCH p=(s {id:'a'})-[:CALLS*0..2]->(t) RETURN t.id AS t, min(length(p)) AS n ORDER BY n, t")
    assert got == [{"t": "a", "n": 0}, {"t": "b", "n": 1}, {"t": "h", "n": 1}, {"t": "c", "n": 2}]


def test_undirected_type_union_with_confidence_floor(cur):
    got = rows(cur, "MATCH p=(s {id:'a'})-[:CALLS|OWNS*0..2]-(t:Symbol) "
                    "WHERE all(e IN relationships(p) WHERE coalesce(e.confidence, 1.0) >= 0.9) "
                    "RETURN t.id AS t, min(length(p)) AS hops ORDER BY hops, t")
    # c is reached only by zig-zagging through the shared callee h; the 0.5 edge b->c is filtered out.
    assert got == [{"t": "a", "hops": 0}, {"t": "b", "hops": 1}, {"t": "h", "hops": 1},
                   {"t": "k", "hops": 1}, {"t": "c", "hops": 2}]


def test_count_subquery_and_math(cur):
    got = rows(cur, "MATCH (t {id:'h'}) RETURN COUNT { (t)-[:CALLS]-() } AS deg, "
                    "size([(t)-[:CALLS]-() | 1]) AS deg2, 0.5 ^ 2 AS pw, log(2.0 + 3) AS ln")[0]
    assert got["deg"] == got["deg2"] == 3 and got["pw"] == 0.25 and abs(got["ln"] - 1.6094379) < 1e-6


def test_datetime_ordering(cur):
    assert rows(cur, "RETURN datetime() < datetime() + duration({seconds: 1}) AS ok") == [{"ok": True}]


def test_exists_subquery(cur):
    got = rows(cur, "MATCH (s:Symbol) WHERE NOT EXISTS { MATCH (s)-[:CALLS]->() } RETURN s.id AS t ORDER BY t")
    assert [r["t"] for r in got] == ["h", "k"]


def test_line_range_seeding(cur):
    got = rows(cur, "MATCH (:File {path:'x.py'})-[:DEFINES]->(s:Symbol) "
                    "WHERE $r IS NULL OR any(x IN $r WHERE s.start_line <= x[1] AND s.end_line >= x[0]) "
                    "RETURN s.id AS t ORDER BY t", {"r": [[7, 8]]})
    assert got == [{"t": "b"}]


def test_merge_case_reads_old_value_before_overwrite(cur):
    q = ("UNWIND $rows AS r MERGE (n:Code {id: r.id}) "
         "ON CREATE SET n.body_changed_at = $now "
         "ON MATCH SET n.body_changed_at = CASE WHEN n.body_hash <> r.body_hash THEN $now ELSE n.body_changed_at END "
         "SET n += r RETURN n.body_changed_at AS t")
    assert rows(cur, q, {"rows": [{"id": "m", "body_hash": "x1"}], "now": 1}) == [{"t": 1}]
    assert rows(cur, q, {"rows": [{"id": "m", "body_hash": "x1"}], "now": 2}) == [{"t": 1}]  # unchanged
    assert rows(cur, q, {"rows": [{"id": "m", "body_hash": "x2"}], "now": 3}) == [{"t": 3}]  # changed


def test_anchor_node_survives_detach_delete_of_its_symbol(cur):
    rows(cur, "MATCH (s {id:'c'}) CREATE (:Lesson {id:'L1'})-[:ANCHORED]->(:Anchor {id:'A1', fqn_at_write:'c'})-[:ON]->(s)")
    rows(cur, "MATCH (n:Code {id:'c'}) DETACH DELETE n")
    got = rows(cur, "MATCH (l:Lesson)-[:ANCHORED]->(a:Anchor) OPTIONAL MATCH (a)-[:ON]->(t) "
                    "RETURN l.id AS l, a.fqn_at_write AS fqn, t IS NULL AS orphaned")
    assert got == [{"l": "L1", "fqn": "c", "orphaned": True}]
