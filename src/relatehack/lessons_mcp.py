"""MCP server for lessons: the write side, kept apart from the read-only code-graph server so that one stays
provably read-only. An agent uses it to record what it learned about the code, look a lesson up, report
whether a lesson helped, and replace or re-anchor lessons.

The store is opened per call (Relate locks per process; see env.py). Config: RELATEHACK_STORE,
RELATEHACK_REPO (default: the root folder's name) and RELATEHACK_ROOT (default: cwd), or the same flags.
Agents write lessons to the project store only. The machine store (RELATEHACK_USER_STORE, default
~/.relatehack/user.rl) holds command lessons shared by every project on the machine; a lesson gets there only
when the user runs `relatehack promote <id>`, because sharing beyond the project needs the user's approval.
Lookups, feedback and supersede reach both stores; lesson ids are unique across them.
"""

import argparse
import os
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from . import env, hook, lessons as L

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


class Ctx:
    def __init__(self, store: str, repo: str | None, root: Path):
        self.store, self.root = store, root.resolve()
        self.repo = repo or self.root.name

        self.machine = env.user_store_path()

    def run(self, fn, write: bool = False, store: str | None = None):
        path = store or self.store
        try:
            if store and write:
                env.ensure_store(path)
            with env.store(path, write=write) as con:
                return fn(con)
        except L.LessonError as e:
            raise ToolError(str(e)) from e
        except env.StoreUnavailable as e:
            raise ToolError(str(e)) from e

    def machine_ready(self) -> bool:
        return bool(self.machine) and Path(self.machine).exists() and self.machine != self.store

    def run_lesson(self, lesson_id: str, fn, write: bool = False):
        """fn(con, repo) on whichever store holds the lesson: the project's, then the machine's."""
        try:
            with env.store(self.store, write=False) as con:
                here = bool(L._rows(con.cursor(), "MATCH (l:Lesson {id: $id}) RETURN l.id AS id", {"id": lesson_id}))
        except env.StoreUnavailable as e:
            raise ToolError(str(e)) from e
        if here or not self.machine_ready():
            return self.run(lambda con: fn(con, self.repo), write=write)
        return self.run(lambda con: fn(con, env.MACHINE_REPO), write=write, store=self.machine)


def build(ctx: Ctx) -> FastMCP:
    mcp = FastMCP("relatehack-lessons")

    @mcp.tool(annotations=WRITE, description=(
        "Record a lesson so future agents don't repeat a mistake. text: one line, the pointer an agent will see "
        "(<=240 chars). anchors: the symbols it is about, as fqn path::scope (or a unique name), a file path, or "
        "a command the lesson is about running: cmd:npx, cmd:git push --force (program, then arguments that must "
        "all appear in order; an argument with * is a glob on one argument, e.g. cmd:git show *:*). where "
        "(command lessons only): narrow it to an environment, any of os:windows|"
        "linux|macos, shell:bash|powershell, host:this, repo:<repo id>, remote:<glob on host/owner/name of the "
        "origin remote, e.g. github.com/someone/*>. Lessons go to this project; if a command lesson holds "
        "for every project on this machine, tell the user they can share it with `relatehack promote <id>`. "
        "kind: pitfall|convention|fix|fact. polarity: do|dont. body: optional detail. Reinforces an existing "
        "lesson instead of duplicating it."))
    def remember(text: str, anchors: list[str], kind: str = "pitfall", polarity: str = "dont", body: str = "",
                 session: str | None = None, where: list[str] | None = None) -> dict:
        res = ctx.run(lambda con: L.remember(con, ctx.repo, text, anchors, kind, polarity, body, session,
                                             root=ctx.root, where=where), write=True)
        return {**res, "store": "project"}

    @mcp.tool(annotations=READ, description=(
        "Lessons relevant to a file and line range: on the code itself, on its callers and callees up to 2 "
        "hops, with status fresh|drifted|stale|orphaned. Omit lines for lessons anchored in the file only. "
        "Or pass command (a shell command line) and shell (bash|powershell) instead of path for the lessons on "
        "the programs it runs, from this project and from the machine store."))
    def lessons_for(path: str | None = None, start_line: int | None = None, end_line: int | None = None,
                    n: int = 10, command: str | None = None, shell: str = "bash") -> dict:
        if command is not None:
            from . import commands as C
            if shell not in C.SHELLS:
                raise ToolError(f"shell must be one of {C.SHELLS}")
            invs, here = C.invocations(command, shell), C.here(ctx.root, ctx.repo)

            def cq(repo):
                return lambda con: [{"id": p.id, "kind": p.kind, "via": p.via, "text": p.text, "line": p.line()}
                                    for p in L.for_command(con.cursor(), repo, invs, here, n=n)]
            out = [{**r, "store": "project"} for r in ctx.run(cq(ctx.repo))]
            if ctx.machine_ready():
                out += [{**r, "store": "machine"} for r in ctx.run(cq(env.MACHINE_REPO), store=ctx.machine)]
            return {"programs": sorted({i.name for i in invs}), "lessons": out[:n]}
        if not path:
            raise ToolError("pass path (a file) or command (a shell command line)")
        ranges = None if start_line is None else [[start_line, end_line or start_line]]
        rel = Path(path)
        if rel.is_absolute():
            try:
                rel = rel.resolve().relative_to(ctx.root)
            except ValueError as e:
                raise ToolError(f"{path} is outside the repo root {ctx.root}") from e

        def q(con):
            cur = con.cursor()
            ptrs = L.for_location(cur, ctx.repo, rel.as_posix(), ranges, n=n, live=L.Live(cur, ctx.repo, ctx.root))
            return {"lessons": [{"id": p.id, "kind": p.kind, "status": p.status, "hops": p.hops, "dir": p.dir,
                                 "via": p.via, "text": p.text, "line": p.line()} for p in ptrs]}
        return ctx.run(q)

    @mcp.tool(annotations=READ, description="One lesson in full: text, body, anchors with status, drift, "
              "and what it supersedes or was superseded by.")
    def lesson(id: str) -> dict:
        return ctx.run_lesson(id, lambda con, repo: L.lesson(con.cursor(), id, L.Live(con.cursor(), repo, ctx.root)))

    @mcp.tool(annotations=READ, description="All lessons with state (default active) and anchors. scope: project "
              "(this repo, default) or machine (command lessons shared by every project on this machine).")
    def list_lessons(state: str | None = "active", scope: str = "project") -> dict:
        if scope == "machine":
            if not ctx.machine_ready():
                return {"lessons": []}
            return {"lessons": ctx.run(lambda con: L.list_lessons(con.cursor(), env.MACHINE_REPO, state),
                                       store=ctx.machine)}
        if scope != "project":
            raise ToolError("scope must be project or machine")
        return {"lessons": ctx.run(lambda con: L.list_lessons(con.cursor(), ctx.repo, state))}

    @mcp.tool(annotations=WRITE, description=(
        "Report what a lesson did at one showing. helped: it changed what you did; also re-verifies it against "
        "the current code, so it shows fresh again. not_applicable: it couldn't inform this change (never counts "
        "against it). wrong: it's false, and retires it; use supersede if you know the correct version. "
        "path: the file you were changing."))
    def feedback(id: str, outcome: str, note: str = "", path: str | None = None, session: str | None = None) -> dict:
        return ctx.run_lesson(id, lambda con, repo: L.feedback(con, id, outcome, session, note, path, root=ctx.root),
                              write=True)

    @mcp.tool(annotations=WRITE, description=(
        "Replace a lesson with a corrected one. anchors default to the old lesson's current targets. where "
        "(command lessons only) defaults to the old lesson's; pass entries as for remember to re-scope it, or "
        "[\"anywhere\"] to drop it."))
    def supersede(id: str, text: str, anchors: list[str] | None = None, kind: str | None = None, body: str = "",
                  session: str | None = None, where: list[str] | None = None) -> dict:
        return ctx.run_lesson(id, lambda con, repo: L.supersede(con, id, text, anchors, kind, body, session,
                                                                root=ctx.root, where=where), write=True)

    @mcp.tool(annotations=READ, description=(
        "Orphaned lessons whose code was moved or renamed, with the symbol each should move to."))
    def reanchor_proposals() -> dict:
        return {"proposals": ctx.run(lambda con: L.reanchor_proposals(con.cursor(), ctx.repo))}

    @mcp.tool(annotations=WRITE, description="Move one anchor (id from lesson or reanchor_proposals) to a symbol "
              "fqn or file path.")
    def reanchor(anchor: str, target: str) -> dict:
        return ctx.run(lambda con: L.reanchor(con, anchor, target), write=True)

    @mcp.tool(annotations=WRITE, description=(
        "Re-index the repo's code graph (no embeddings, a few seconds). Needed before anchoring a lesson to "
        "code written since the last index."))
    def reindex() -> dict:
        try:
            return hook.reindex(hook.Config(store=ctx.store, repo=ctx.repo, root=ctx.root))
        except env.StoreUnavailable as e:
            raise ToolError(str(e)) from e

    return mcp


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="relatehack-lessons-mcp", description="Lessons MCP server (stdio).")
    ap.add_argument("--store", default=os.environ.get("RELATEHACK_STORE"), help="env RELATEHACK_STORE")
    ap.add_argument("--repo", default=os.environ.get("RELATEHACK_REPO"), help="env RELATEHACK_REPO")
    ap.add_argument("--root", default=os.environ.get("RELATEHACK_ROOT") or os.getcwd(), help="env RELATEHACK_ROOT")
    args = ap.parse_args(argv)
    if not args.store:
        ap.error("--store or RELATEHACK_STORE is required")
    build(Ctx(args.store, args.repo, Path(args.root))).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
