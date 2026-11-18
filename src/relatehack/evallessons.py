"""Eval 2: did the lessons the hook showed help? Measured from real use, not from gold queries.

Inputs are the two traces dogfooding leaves behind:
  - `.relatehack/hook.jsonl`: one line per hook call, with every pointer it showed (lesson id, status, hops, dir);
  - the store's `(:Session)-[:SAW {at, outcome, note, path}]->(:Lesson)` feedback reports.

Each report is joined to the showing it was about: the latest earlier showing of the same lesson within
`window_s`, preferring one in the same session, then on the same path. A showing gets at most one report.
Showings with no report are `unreported`, which is not the same as unhelpful: agents under-report.

The headline is what the graph adds over a 0-hop baseline: a 0-hop hook (lessons anchored on the touched
symbols only) would have shown exactly the `hops == 0` pointers, so every `helped` at `hops >= 1` is a lesson only
the graph walk found, and every `not_applicable` at `hops >= 1` is noise the walk added.

A lesson shown again in the same session (before the hook showed each lesson once per session) inflates both
`shown` and `not_applicable`, so `distinct` also counts each (session, lesson) pair once, with its best outcome.

All numbers here are measured. Counts are small, so rates come with Wilson 95% intervals."""
from __future__ import annotations

import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

from .evalcode import RESULTS, ROOT, stamp

OUTCOMES = ("helped", "not_applicable", "wrong", "unreported")
WINDOW_S = 2 * 3600
# A (session, lesson) pair takes the first of these outcomes any of its showings got.
PAIR_ORDER = ("wrong", "helped", "not_applicable", "unreported")


def load_log(path: str | Path, since: float | None = None, exclude_sessions: set[str] | None = None) -> list[dict]:
    """hook.jsonl -> call records (bad lines skipped). `since` is a unix time in seconds."""
    out = []
    p = Path(path)
    if not p.is_file():
        return out
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict) or "at" not in r:
            continue
        if since is not None and r["at"] < since:
            continue
        if exclude_sessions and r.get("session") in exclude_sessions:
            continue
        out.append(r)
    out.sort(key=lambda r: r["at"])
    return out


def load_reports(cur, since: float | None = None) -> list[dict]:
    """SAW feedback edges -> [{lesson, session, at (seconds), outcome, path, note}]."""
    cur.execute("MATCH (s:Session)-[r:SAW]->(l:Lesson) RETURN l.id AS lesson, s.id AS session, r.at AS at, "
                "r.outcome AS outcome, r.path AS path, r.note AS note ORDER BY at")
    rows = []
    for r in cur.fetchall():
        at = (r["at"] or 0) / 1000.0
        if since is not None and at < since:
            continue
        rows.append({"lesson": r["lesson"], "session": r["session"], "at": at, "outcome": r["outcome"],
                     "path": r["path"], "note": r["note"]})
    return rows


def _same_path(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    a, b = a.replace("\\", "/"), b.replace("\\", "/")
    return a == b or a.endswith("/" + b) or b.endswith("/" + a)


def showings(calls: list[dict]) -> list[dict]:
    """Flatten calls into one row per pointer shown."""
    out = []
    for c in calls:
        for i, s in enumerate(c.get("shown") or []):
            out.append({"lesson": s.get("id"), "session": c.get("session"), "at": c["at"], "path": c.get("path"),
                        "tool": c.get("tool"), "hops": s.get("hops"), "dir": s.get("dir"), "status": s.get("status"),
                        "rank": i, "outcome": "unreported", "note": None})
    return out


def join(shown: list[dict], reports: list[dict], window_s: float = WINDOW_S) -> tuple[list[dict], list[dict]]:
    """Attach each report to one showing (in place). Returns (shown, reports that matched no showing)."""
    by_lesson: dict[str, list[dict]] = defaultdict(list)
    for s in shown:
        by_lesson[s["lesson"]].append(s)
    orphans = []
    for r in reports:
        cands = [s for s in by_lesson.get(r["lesson"], ())
                 if s["outcome"] == "unreported" and r["at"] - window_s <= s["at"] <= r["at"] + 1.0]
        if not cands:
            orphans.append(r)
            continue
        known = r["session"] not in (None, "", "unattributed")

        def pref(s):
            return (known and s["session"] == r["session"], _same_path(s["path"], r["path"]), s["at"])
        best = max(cands, key=pref)
        best["outcome"], best["note"] = r["outcome"], r["note"]
    return shown, orphans


def distinct(shown: list[dict]) -> list[dict]:
    """One row per (session, lesson): the first showing, with the pair's best outcome. Showings without a
    session stay separate, because nothing says they were the same agent."""
    pairs: dict[tuple, dict] = {}
    for i, s in enumerate(shown):
        key = (s["session"], s["lesson"]) if s["session"] else (None, i)
        cur = pairs.setdefault(key, dict(s))
        if PAIR_ORDER.index(s["outcome"]) < PAIR_ORDER.index(cur["outcome"]):
            cur["outcome"], cur["note"] = s["outcome"], s["note"]
    return list(pairs.values())


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return round((c - h) / d, 3), round((c + h) / d, 3)


def _bucket(rows: list[dict]) -> dict:
    c = Counter(r["outcome"] for r in rows)
    reported = c["helped"] + c["not_applicable"] + c["wrong"]
    return {"shown": len(rows), **{o: c[o] for o in OUTCOMES}, "reported": reported,
            "helped_rate": round(c["helped"] / reported, 3) if reported else None,
            "helped_ci95": wilson(c["helped"], reported)}


def _hop_group(r: dict) -> str:
    if r["dir"] == "command":
        return "command"
    h = r["hops"]
    return "here (0)" if h == 0 else f"{r['dir']} ({h})"


def run(calls: list[dict], reports: list[dict], window_s: float = WINDOW_S) -> dict:
    shown, orphans = join(showings(calls), reports, window_s)
    outcomes = Counter(c.get("outcome", "not logged (before PR #13)") for c in calls)
    ms = sorted(c["ms"] for c in calls if isinstance(c.get("ms"), (int, float)))
    pct = lambda q: ms[min(len(ms) - 1, int(q * len(ms)))] if ms else None  # noqa: E731
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in shown:
        groups[_hop_group(r)].append(r)
    lessons: dict[str, list[dict]] = defaultdict(list)
    for r in shown:
        lessons[r["lesson"] or "?"].append(r)
    code = [r for r in shown if r["dir"] != "command"]
    graph = [r for r in code if r["hops"] and r["hops"] > 0]
    base = [r for r in code if r["hops"] == 0]
    distinct_helped_graph_only = sorted({r["lesson"] for r in graph if r["outcome"] == "helped"}
                                        - {r["lesson"] for r in base if r["outcome"] == "helped"})
    return {
        "stamp": stamp(None),
        "window_s": window_s,
        "calls": {"total": len(calls), "with_pointers": sum(1 for c in calls if c.get("shown")),
                  "sessions": len({c.get("session") for c in calls if c.get("session")}),
                  "by_tool": dict(Counter(c.get("tool") or "?" for c in calls)),
                  "outcome": dict(outcomes), "needle_missing": sum(1 for c in calls if c.get("needle_missing")),
                  "repeats_held_back": sum(len(c.get("repeats") or ()) for c in calls),
                  "ms_p50": pct(0.5), "ms_p95": pct(0.95)},
        "pointers": _bucket(shown),
        "distinct": _bucket(distinct(shown)),
        "by_hops": {k: _bucket(v) for k, v in sorted(groups.items())},
        "by_status": {k: _bucket([r for r in shown if r["status"] == k])
                      for k in sorted({r["status"] for r in shown if r["status"]})},
        "by_tool": {k: _bucket([r for r in shown if r["tool"] == k]) for k in sorted({r["tool"] or "?" for r in shown})},
        "by_lesson": {k: _bucket(v) for k, v in sorted(lessons.items(), key=lambda kv: (-len(kv[1]), kv[0]))},
        "baseline_0hop": _bucket(base),
        "commands": _bucket([r for r in shown if r["dir"] == "command"]),
        "graph_added": {**_bucket(graph), "lessons_helped_only_via_graph": distinct_helped_graph_only},
        "unmatched_reports": [{k: r[k] for k in ("lesson", "outcome", "path")} for r in orphans],
    }


def _fmt(b: dict) -> str:
    ci = f" [{b['helped_ci95'][0]:.2f}–{b['helped_ci95'][1]:.2f}]" if b["helped_ci95"] else ""
    rate = f"{b['helped_rate']:.2f}{ci}" if b["helped_rate"] is not None else "–"
    return (f"| {b['shown']} | {b['helped']} | {b['not_applicable']} | {b['wrong']} | {b['unreported']} | {rate} |")


def render(res: dict) -> str:
    c = res["calls"]
    out = [f"# Eval 2: lesson pointers in use (measured, {res['stamp']['at']}, {res['stamp']['git_sha']})", "",
           f"Hook calls: {c['total']} in {c['sessions']} sessions ({c['by_tool']}); {c['with_pointers']} showed "
           f"at least one pointer. Outcomes: {c['outcome']}. Edits whose old_string wasn't on disk: "
           f"{c['needle_missing']}. Repeats held back (already shown in the session): {c.get('repeats_held_back', 0)}. "
           f"Latency p50 {c['ms_p50']} ms, p95 {c['ms_p95']} ms.", "",
           "helped rate = helped / reported, Wilson 95% interval. Unreported is not unhelpful. distinct counts "
           "each (session, lesson) pair once, with its best outcome.", "",
           "| group | shown | helped | not applicable | wrong | unreported | helped rate |",
           "|---|---|---|---|---|---|---|",
           "| all pointers " + _fmt(res["pointers"]),
           "| distinct (session, lesson) " + _fmt(res["distinct"]),
           "| 0-hop baseline " + _fmt(res["baseline_0hop"]),
           "| added by graph walk " + _fmt(res["graph_added"]),
           "| command lessons " + _fmt(res["commands"])]
    out += ["", "| hops | shown | helped | not applicable | wrong | unreported | helped rate |", "|---|---|---|---|---|---|---|"]
    out += [f"| {k} " + _fmt(v) for k, v in res["by_hops"].items()]
    out += ["", "| status | shown | helped | not applicable | wrong | unreported | helped rate |", "|---|---|---|---|---|---|---|"]
    out += [f"| {k} " + _fmt(v) for k, v in res["by_status"].items()]
    out += ["", "| lesson | shown | helped | not applicable | wrong | unreported | helped rate |", "|---|---|---|---|---|---|---|"]
    out += [f"| {k} " + _fmt(v) for k, v in res["by_lesson"].items()]
    g = res["graph_added"]["lessons_helped_only_via_graph"]
    out += ["", f"Lessons that helped only when reached through the graph: {', '.join(g) if g else 'none yet'}."]
    if res["unmatched_reports"]:
        out += [f"Reports with no showing in the log (outside the window, or reported without a hook showing): "
                f"{len(res['unmatched_reports'])}."]
    return "\n".join(out)


def _inside(path: str | Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def results_dir(store: str | Path, log: str | Path, root: Path = ROOT) -> Path:
    """Where `--save` writes. This repo's `benchmarks/results/` only when both the store and the hook log are
    this repo's. Otherwise `<store dir>/eval/` next to the store. Saved results carry paths and lesson ids, and a
    work store's would put work paths into a repo that goes public (docs/upkeep.md, "Work repos and redaction")."""
    if _inside(store, root) and _inside(log, root):
        return root / "benchmarks" / "results"
    return Path(store).resolve().parent / "eval"


def save(res: dict, name: str, out_dir: Path = RESULTS) -> Path:
    if not name or Path(name).name != name or name in (".", ".."):
        raise ValueError(f"--save takes a plain name, not a path: {name!r}")
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{name}.json"
    p.write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
    (out_dir / f"{name}.md").write_text(render(res) + "\n", encoding="utf-8")
    return p


def parse_since(s: str | None) -> float | None:
    """'2026-11-13' or '2026-11-13T09:00' (local time) -> unix seconds."""
    if not s:
        return None
    fmt = "%Y-%m-%dT%H:%M" if "T" in s else "%Y-%m-%d"
    return time.mktime(time.strptime(s, fmt))
