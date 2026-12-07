"""Run one read-only Cypher query on a Relate store: python scripts/cypher.py store/demo.rl "MATCH (l:Lesson) RETURN l.text"

With no query, shows each lesson, what it is anchored to and which functions call that code."""

import sys

from relatehack import env

DEFAULT = """MATCH (l:Lesson)-[:ANCHORED]->(:Anchor)-[:ON]->(s:Symbol)
OPTIONAL MATCH (c:Symbol)-[:CALLS]->(s)
RETURN l.text AS lesson, s.fqn AS anchored_to, collect(DISTINCT c.name) AS called_by"""

if len(sys.argv) < 2:
    sys.exit(__doc__)
query = sys.argv[2] if len(sys.argv) > 2 else DEFAULT
if len(sys.argv) < 3:
    print(query + "\n")
with env.store(sys.argv[1]) as con:
    cur = con.cursor()
    cur.execute(query)
    for row in cur.fetchall():
        for key, value in dict(row).items():
            print(f"{key}: {value}")
        print()
