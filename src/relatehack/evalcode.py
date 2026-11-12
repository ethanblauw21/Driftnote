"""Code-retrieval eval: MRR@10 per arm on hand-written gold, paired bootstrap CI95 against a baseline arm.

Gold lives in benchmarks/gold/<repo>.jsonl ({id, class: NAMED|DESCRIBED, query, gold: [fqn...]}).
Gold was written from source, blind to the retriever. Rank = first position of any gold fqn in
the final top-k (never a shortlist). Every result row is stamped with the stack that produced it.
"""

import importlib.metadata as md
import json
import random
import subprocess
import time
from pathlib import Path

from . import EXTRACTOR_VERSION, search
from .embed import Embedder
from .extract import _no_window

ROOT = Path(__file__).resolve().parents[2]
GOLD = ROOT / "benchmarks" / "gold"
RESULTS = ROOT / "benchmarks" / "results"
K = 10


def load_gold(repo: str) -> list[dict]:
    lines = (GOLD / f"{repo}.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(ln) for ln in lines if ln.strip()]


def check_gold(cur, repo: str, gold: list[dict]) -> list[str]:
    cur.execute("MATCH (s:Symbol {repo: $r}) RETURN s.fqn AS f", {"r": repo})
    known = {r["f"] for r in cur.fetchall()}
    return [f"{q['id']}: {g}" for q in gold for g in q["gold"] if g not in known]


def rank_of(hits: list[search.Hit], gold: list[str]) -> int:
    want = set(gold)
    return next((i for i, h in enumerate(hits, 1) if h.fqn in want), 0)


def rr(rank: int) -> float:
    return 1.0 / rank if 0 < rank <= K else 0.0


def paired_ci(base: list[float], arm: list[float], n: int = 5000, seed: int = 0) -> tuple[float, float, float]:
    d = [a - b for a, b in zip(arm, base)]
    if not d:
        return 0.0, 0.0, 0.0
    rnd = random.Random(seed)
    means = sorted(sum(rnd.choice(d) for _ in d) / len(d) for _ in range(n))
    return sum(d) / len(d), means[int(0.025 * n)], means[int(0.975 * n) - 1]


def stamp(embedder: Embedder | None) -> dict:
    sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                         stdin=subprocess.DEVNULL, **_no_window()).stdout.strip() or "uncommitted"
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "src"], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, **_no_window()).stdout.strip()
    return {
        "git_sha": sha + ("+dirty" if dirty else ""),
        "extractor_version": EXTRACTOR_VERSION,
        "relate_db": md.version("relate-db"),
        "embed_model": embedder.model_id if embedder else None,
        "embed_dim": embedder.dim if embedder else None,
        "query_prefix": getattr(embedder, "query_prefix", None),
        "rrf_k": search.RRF_K,
        "k": K,
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }


def run(cur, repos: list[str], embedder: Embedder, arms=search.ARMS, baseline: str = "vector") -> dict:
    per_query = []
    for repo in repos:
        gold = load_gold(repo)
        bad = check_gold(cur, repo, gold)
        if bad:
            raise ValueError(f"{repo}: gold fqns not in the store: {bad[:5]}")
        for q in gold:
            row = {"repo": repo, "id": q["id"], "class": q["class"], "ranks": {}}
            for arm in arms:
                hits = search.search(cur, q["query"], embedder=embedder, repo=repo, k=K, arm=arm)
                row["ranks"][arm] = rank_of(hits, q["gold"])
            per_query.append(row)

    def table(rows: list[dict]) -> dict:
        out = {"n": len(rows)}
        base = [rr(r["ranks"][baseline]) for r in rows]
        for arm in arms:
            vals = [rr(r["ranks"][arm]) for r in rows]
            mean = sum(vals) / len(vals) if vals else 0.0
            cell = {"mrr": round(mean, 3), "hit@10": round(sum(v > 0 for v in vals) / max(len(vals), 1), 3)}
            if arm != baseline:
                delta, lo, hi = paired_ci(base, vals)
                cell.update(delta=round(delta, 3), ci95=[round(lo, 3), round(hi, 3)],
                            up=sum(a > b for a, b in zip(vals, base)), down=sum(a < b for a, b in zip(vals, base)))
            out[arm] = cell
        return out

    groups: dict[str, dict] = {}
    for scope in repos + ["pooled"]:
        rows = per_query if scope == "pooled" else [r for r in per_query if r["repo"] == scope]
        for cls in ("NAMED", "DESCRIBED", "ALL"):
            sel = rows if cls == "ALL" else [r for r in rows if r["class"] == cls]
            if sel:
                groups[f"{scope}/{cls}"] = table(sel)
    return {"stamp": stamp(embedder), "baseline": baseline, "groups": groups, "per_query": per_query}


def render(result: dict, arms=search.ARMS) -> str:
    base = result["baseline"]
    head = "| group | n | " + " | ".join(arms) + " |"
    lines = [head, "|" + "---|" * (len(arms) + 2)]
    for g, t in result["groups"].items():
        cells = []
        for arm in arms:
            c = t[arm]
            cells.append(f"{c['mrr']:.3f}" if arm == base else
                         f"{c['mrr']:.3f} ({c['delta']:+.3f}, CI {c['ci95'][0]:+.3f}..{c['ci95'][1]:+.3f})")
        lines.append(f"| {g} | {t['n']} | " + " | ".join(cells) + " |")
    s = result["stamp"]
    lines.append("")
    lines.append(f"MRR@{s['k']} (measured). Deltas vs `{base}`, paired bootstrap CI95 (5,000 resamples, seed 0). "
                 f"Stack: {s['embed_model']} dim {s['embed_dim']}, query prefix {s['query_prefix']!r}, "
                 f"relate-db {s['relate_db']}, extractor v{s['extractor_version']}, git {s['git_sha']}, {s['at']}.")
    return "\n".join(lines)


def save(result: dict, name: str) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    path = RESULTS / f"{name}.json"
    path.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    (RESULTS / f"{name}.md").write_text(render(result) + "\n", encoding="utf-8")
    return path
