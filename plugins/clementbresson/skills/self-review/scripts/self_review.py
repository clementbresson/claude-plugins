#!/usr/bin/env python3
"""self-review: review the work checked out here in blind rounds, fix everything each round
confirms, and stop when a round confirms nothing new, or after five rounds.

  self_review.py start [--base REF]   begin a run on this checkout; prints RUN
  self_review.py round RUN            snapshot the working tree and prepare the next round's review
  self_review.py candidates RUN       gather the round's findings (peer-review's `candidates`)
  self_review.py phase RUN NAME       note that a phase begins: verify or fix in a round, analyze or write after
  self_review.py close RUN            record the round's verdicts and fixes, then decide: next round, converged or stopped
  self_review.py build RUN            check RUN/report.json (and RUN/analysis.json), write RUN/self-review.html
  self_review.py cleanup RUN          remove the review worktree, print the rounds and where the time went

Each round is a peer-review of the working tree, with peer-review's own reviewers,
verifiers and bar, from the sibling skill folder. The rounds are blind. A round's workspace
always sits at the same path, is rebuilt from nothing, and holds one commit, on top of the
merge base, with the code as it stands. Nothing in it tells which round it is or what was
fixed before. The run's history lives apart, in RUN.

A second line of commits, one per round, each the child of the one before, is kept only
in RUN/run.json. `git blame` on it tells which round's fixes wrote the lines a later
finding sits on.
"""

import argparse
import datetime
import html
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

SKILLS = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True  # leave no __pycache__ in the plugin's folders
sys.path.insert(0, str(SKILLS / "peer-review" / "scripts"))
import review as peer  # noqa: E402  (peer-review's machinery, shipped in the same plugin)
from review import ReviewError, git, text  # noqa: E402

TEMPLATE = Path(__file__).resolve().parent.parent / "template" / "self-review.html"
RUNS_FOLDER = ".self-review"
MAX_ROUNDS = 5
SNAPSHOT_MESSAGE = "Changes under review"
STATUSES = ("fixed", "needs-decision", "wrong")
UNFIXED = ("needs-decision", "wrong")
ROUND_PHASES = ("prepare", "review", "group", "verify", "fix")
AFTER_PHASES = ("analyze", "write", "build", "publish")
CAUSES = ("unclear-rule", "conflicting-patterns", "tech-debt", "missing-knowledge", "too-large",
          "fix-quality", "review-noise", "open-decision", "other")
OWNERS = ("codebase", "process")
FINDING_FIELDS = ("kind", "severity", "title", "file", "line", "endLine", "chain", "trigger", "impact", "fix")
SHA_LINE = re.compile(r"^([0-9a-f]{40,64}) \d+ \d+", re.M)


# ---------------------------------------------------------------- the run

def load_run(path):
    run_dir = Path(path).resolve()
    return run_dir, peer.read_json(run_dir / "run.json", "run (start one with `start`)")


def save_run(run_dir, run):
    peer.write_json(run_dir / "run.json", run)


def open_round(run):
    return run["rounds"][-1] if run["rounds"] and run["rounds"][-1]["status"] == "open" else None


def working_tree(root):
    """The checkout as it stands, as a git tree: changes and untracked files included, ignored
    files left out. It goes through a copy of the index, so the user's staging area is untouched."""
    index = Path(git("rev-parse", "--git-path", "index", cwd=root).strip())
    index = index if index.is_absolute() else root / index
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "index"
        if index.exists():
            shutil.copyfile(index, copy)
        env = {"GIT_INDEX_FILE": str(copy)}
        git("add", "--all", "--", ":/", cwd=root, env=env)
        return git("write-tree", cwd=root, env=env).strip()


def commit_tree(root, tree, parent, message):
    """A commit object outside every branch. It uses the user's git identity, or a neutral one."""
    env = {}
    if not git("config", "user.email", cwd=root, ok=(0, 1)).strip():
        env = {"GIT_AUTHOR_NAME": "Working tree", "GIT_AUTHOR_EMAIL": "working-tree@localhost",
               "GIT_COMMITTER_NAME": "Working tree", "GIT_COMMITTER_EMAIL": "working-tree@localhost"}
    return git("commit-tree", tree, "-p", parent, "-m", message, cwd=root, env=env).strip()


def tree_of(root, commit):
    return git("rev-parse", commit + "^{tree}", cwd=root).strip()


def changed_paths(root, before, after):
    """Files that differ between two trees, with their added and deleted line counts."""
    fields = git("diff", "--no-renames", "--numstat", "-z", before, after, cwd=root).split("\0")
    out = []
    for field in fields:
        if field.count("\t") >= 2:
            added, deleted, path = field.split("\t", 2)
            out.append({"path": path, "added": int(added) if added.isdigit() else 0,
                        "deleted": int(deleted) if deleted.isdigit() else 0})
    return out


def round_target(run, head):
    """What peer-review's build_workspace needs: the snapshot commit as the head to review."""
    pr = run.get("pr")
    owner = name = None
    if pr:
        m = peer.PR_URL_RE.match(pr["url"])
        owner, name = m.group(2), m.group(3)
    return {"pr": pr, "owner": owner, "name": name, "head": head, "baseSha": run["baseSha"],
            "base": run["base"], "label": f"working-tree-{run['slug']}", "branch": run["branch"]}


# ---------------------------------------------------------------- commands

def cmd_start(args):
    started = peer.now()
    root = peer.repo_root()
    branch = git("rev-parse", "--abbrev-ref", "HEAD", cwd=root).strip()
    if branch == "HEAD":
        branch = "detached-" + git("rev-parse", "--short", "HEAD", cwd=root).strip()
    slug = peer.branch_label(branch)

    # The pull request of this branch, when there is one, gives the intent and the base.
    pr = peer.gh_pr(None, root)
    if pr and (pr.get("state") != "OPEN" or pr.get("headRefName") != branch):
        pr = None
    if not args.base and pr and peer.has_commit(pr["baseRefOid"], root):
        m = peer.PR_URL_RE.match(pr["url"])
        base = f"{peer.remote_for(m.group(2), m.group(3), root)}/{pr['baseRefName']}"
        base_sha = pr["baseRefOid"]
    else:
        base = peer.resolve_base(args.base, root)
        base_sha = git("rev-parse", base + "^{commit}", cwd=root).strip()
    merge_base = git("merge-base", base_sha, "HEAD", cwd=root, ok=(0, 1)).strip()
    if not merge_base:
        raise ReviewError(f"This checkout shares no history with {base}.")
    tree = working_tree(root)
    if tree == tree_of(root, merge_base):
        raise ReviewError(f"There is nothing to review: this checkout does not differ from {base}.")

    run_dir = peer.workspace_base(root, RUNS_FOLDER) / slug
    if (run_dir / "run.json").exists():
        previous = json.loads((run_dir / "run.json").read_text())
        if previous.get("workspace"):
            peer.remove_worktree(Path(previous["workspace"]), root)
    shutil.rmtree(run_dir, ignore_errors=True)
    run_dir.mkdir(parents=True)
    run = {
        "root": str(root), "slug": slug, "branch": branch, "repo": root.name,
        "base": base, "baseSha": base_sha, "mergeBase": merge_base,
        "pr": pr and {k: pr.get(k) for k in ("number", "url", "title", "body", "author", "state", "isDraft",
                                              "baseRefName", "headRefName", "closingIssuesReferences")},
        "startedAt": started.isoformat(timespec="seconds"), "maxRounds": MAX_ROUNDS,
        "status": "running", "workspace": None, "rounds": [], "hotFiles": [],
    }
    save_run(run_dir, run)
    peer.mark(run_dir, "prepare", 1, at=started)

    files = changed_paths(root, tree_of(root, merge_base), tree)
    print(f"run        {run_dir}")
    print(f"branch     {branch}" + (f"  (pull request #{pr['number']}: {pr['title']})" if pr else ""))
    print(f"diff       {base} {merge_base[:10]} .. working tree, uncommitted changes included")
    print(f"files      {len(files)} changed")
    print(f"rounds     up to {MAX_ROUNDS}; each one reviews, verifies, then fixes everything confirmed")


def cmd_round(args):
    run_dir, run = load_run(args.run)
    if run["status"] != "running":
        raise ReviewError(f"This run is over ({run['status']}). Start a new one to review again.")
    if open_round(run):
        raise ReviewError(f"Round {run['rounds'][-1]['n']} is still open: close it first.")
    n = len(run["rounds"]) + 1
    peer.mark(run_dir, "prepare", n)
    root = Path(run["root"])
    tree = working_tree(root)
    if tree == tree_of(root, run["mergeBase"]):
        raise ReviewError(f"There is nothing to review: this checkout does not differ from {run['base']}.")
    # Reviewers get one commit on the merge base: committed and fixed lines look alike.
    head = commit_tree(root, tree, run["mergeBase"], SNAPSHOT_MESSAGE)
    chain = commit_tree(root, tree, run["rounds"][-1]["chain"] if run["rounds"] else run["mergeBase"],
                        f"Round {n}")
    ws = peer.workspace_base(root) / f"working-tree-{run['slug']}"
    ctx = peer.build_workspace(root, ws, round_target(run, head), "working-tree", commits_tip="HEAD")

    run["workspace"] = str(ws)
    run["coverage"] = {
        "files": len(ctx["files"]),
        "setAside": sorted({f["tag"] for f in ctx["files"] if f["tag"]}),
        "setAsideCount": sum(1 for f in ctx["files"] if f["tag"]),
        "slices": len(ctx["slices"]),
        "lenses": ctx["lenses"],
        "rules": [r["path"] for r in ctx["ruleFiles"] if r["changedFilesInScope"]],
        "commits": len(ctx["commits"]),
    }
    run["rounds"].append({"n": n, "status": "open", "tree": tree, "head": head, "chain": chain,
                          "slices": len(ctx["slices"]), "reviewers": len(ctx["slices"]) * len(ctx["lenses"])})
    save_run(run_dir, run)
    peer.mark(run_dir, "review", n)

    print(f"round      {n} of {MAX_ROUNDS}")
    print(f"workspace  {ws}")
    peer.print_slices(ctx)


def cmd_candidates(args):
    run_dir, run = load_run(args.run)
    current = open_round(run)
    if not current:
        raise ReviewError("No round is open: start one with `round`.")
    peer.mark(run_dir, "group", current["n"])
    peer.cmd_candidates(argparse.Namespace(workspace=run["workspace"]))


def cmd_phase(args):
    run_dir, run = load_run(args.run)
    current = open_round(run)
    if current and args.name not in ("verify", "fix"):
        raise ReviewError(f"Round {current['n']} is open: its phases are verify and fix.")
    if not current and args.name not in ("analyze", "write"):
        raise ReviewError("No round is open: after the rounds, the phases are analyze and write.")
    peer.mark(run_dir, args.name, current and current["n"])
    print(f"{args.name} begins" + (f" (round {current['n']})" if current else ""))


def read_fixes(ws, confirmed, earlier):
    """WS/fixes.json: one entry per confirmed verdict, saying what was done about it."""
    path = ws / "fixes.json"
    if not path.exists():
        return {}, [f"Missing {path}: one entry per confirmed verdict, saying how it was handled"]
    try:
        entries = json.loads(path.read_text())
    except ValueError as e:
        return {}, [f"fixes.json is not valid JSON: {e}"]
    if not isinstance(entries, list):
        return {}, ["fixes.json must hold a JSON array"]
    groups = {frozenset(v["candidates"]): v["candidates"][0] for v in confirmed}
    out, errors = {}, []
    for i, e in enumerate(entries, 1):
        label = f"fixes[{i}]"
        ids = e.get("candidates") if isinstance(e, dict) else None
        valid = isinstance(ids, list) and all(isinstance(c, str) for c in ids)
        key = groups.get(frozenset(ids)) if valid else None
        if not key:
            errors.append(f"{label}: {ids} is not the candidate list of a confirmed verdict")
            continue
        if key in out:
            errors.append(f"{label}: {key} already has an entry")
            continue
        if e.get("status") not in STATUSES:
            errors.append(f'{label}: "status" must be one of {", ".join(STATUSES)}')
        if not text(e.get("note")):
            errors.append(f'{label}: "note" says what was changed, or why nothing was')
        same = e.get("sameAs")
        if same is not None and same not in earlier:
            errors.append(f'{label}: "sameAs" must name a finding of an earlier round, such as R1-C3')
        out[key] = e
    for key in groups.values():
        if key not in out:
            errors.append(f"{key} was confirmed, but fixes.json does not say how it was handled")
    return out, errors


def written_by_fix(root, run, current, finding):
    """The latest round whose fixes wrote the lines the finding sits on, or None when they
    come from the branch itself. Round k's chain commit holds the fixes of round k - 1."""
    line, end = finding.get("line"), finding.get("endLine") or finding.get("line")
    if current["n"] == 1 or finding.get("side") != "new" or not peer.integer(line) or not peer.integer(end):
        return None
    chains = {r["chain"]: r["n"] - 1 for r in run["rounds"][1:]}
    out = git("blame", "--porcelain", "-L", f"{line},{max(line, end)}", current["chain"], "--",
              finding["file"], cwd=root, ok=(0, 128))
    rounds = {chains[sha] for sha in SHA_LINE.findall(out) if sha in chains}
    return max(rounds) if rounds else None


def leaves_nothing_new(finding, earlier):
    """A finding left unfixed again, and already left unfixed in an earlier round."""
    same = earlier.get(finding.get("sameAs"))
    return finding["status"] in UNFIXED and same is not None and same["status"] in UNFIXED


def hot_files(run):
    rounds_by_path = {}
    for r in run["rounds"]:
        for c in r.get("changed", []):
            rounds_by_path.setdefault(c["path"], []).append(r["n"])
    return [{"path": p, "rounds": ns} for p, ns in sorted(rounds_by_path.items()) if len(ns) > 1]


def archive_round(run_dir, ws, root, current, after):
    dest = run_dir / "rounds" / str(current["n"])
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    for name in ("context.json", "candidates.json", "fixes.json"):
        if (ws / name).exists():
            shutil.copyfile(ws / name, dest / name)
    for folder in ("findings", "verdicts"):
        if (ws / folder).exists():
            shutil.copytree(ws / folder, dest / folder)
    (dest / "fixes.patch").write_text(git("diff", "--no-color", current["tree"], after, cwd=root))


def cmd_close(args):
    run_dir, run = load_run(args.run)
    current = open_round(run)
    if not current:
        raise ReviewError("No round is open: start one with `round`.")
    n, root = current["n"], Path(run["root"])
    ws, ctx = peer.load_workspace(run["workspace"])
    candidates = peer.read_json(ws / "candidates.json", "candidates (run `candidates` first)")
    by_id = {c["id"]: c for c in candidates}
    verdicts, errors = peer.load_verdicts(ws, list(by_id))
    confirmed = [v for v in verdicts if v["verdict"] == "confirmed"]
    earlier = {f["ref"]: f for r in run["rounds"][:-1] for f in r["findings"]}
    entries, problems = read_fixes(ws, confirmed, earlier) if confirmed else ({}, [])
    errors += problems
    after = working_tree(root)
    changed = changed_paths(root, current["tree"], after)
    if any(e.get("status") == "fixed" for e in entries.values()) and not changed:
        errors.append("fixes.json marks findings fixed, but the working tree has not changed since the round began")
    if errors:
        print("Round not closed:\n- " + "\n- ".join(errors), file=sys.stderr)
        sys.exit(1)

    findings = []
    for v in confirmed:
        key = v["candidates"][0]
        source = {**by_id.get(key, {}), **{k: v[k] for k in FINDING_FIELDS if k in v}}
        entry = entries[key]
        finding = {"ref": f"R{n}-{key}", "candidates": v["candidates"],
                   **{k: source.get(k) for k in FINDING_FIELDS}, "side": source.get("side", "new"),
                   "reason": v.get("reason"), "checked": v.get("checked") or [],
                   "status": entry["status"], "note": entry["note"], "sameAs": entry.get("sameAs")}
        finding["writtenByFixOf"] = written_by_fix(root, run, current, finding)
        findings.append(finding)

    outcomes = {verdict: 0 for verdict in peer.VERDICTS}
    for v in verdicts:
        outcomes[v["verdict"]] += len(v["candidates"])
    spans = peer.phase_spans(peer.load_marks(run_dir))
    agents = peer.review_agents(ws, ctx, peer.phase_start(spans, "review", n),
                                peer.phase_start(spans, "verify", n) or peer.phase_start(spans, "group", n))
    converged = not changed and all(leaves_nothing_new(f, earlier) for f in findings)
    archive_round(run_dir, ws, root, current, after)
    current.update({
        "status": "closed", "afterTree": after, "candidates": len(candidates), "verifiers": len(verdicts),
        "outcomes": outcomes, "findings": findings, "changed": changed, "agents": agents,
        "converged": converged, "closedAt": peer.now().isoformat(timespec="seconds"),
    })
    if converged:
        run["status"] = "converged"
    elif n >= MAX_ROUNDS:
        run["status"] = "not-converged"
    run["hotFiles"] = hot_files(run)
    save_run(run_dir, run)
    # The round ends here: what follows is the next round, the analysis or the report.
    next_phase = {"running": ("prepare", n + 1), "converged": ("write", None), "not-converged": ("analyze", None)}
    peer.mark(run_dir, *next_phase[run["status"]])

    print("\n".join(trend_lines(run, spans)))
    fixed = sum(1 for f in findings if f["status"] == "fixed")
    if converged:
        extra = " but issues already left for a person" if findings else ""
        print(f"converged  round {n} confirmed nothing{extra}. Next: write report.json, then `build`.")
    elif run["status"] == "not-converged":
        print(f"stopped    {MAX_ROUNDS} rounds, and round {n} still confirmed {len(findings)} "
              f"({fixed} fixed). Next: the analysis.")
    else:
        print(f"next       round {n + 1}: run `round`.")


# ---------------------------------------------------------------- reporting

def round_seconds(spans, n):
    return sum(s["seconds"] for s in spans if s["round"] == n)


def trend_lines(run, spans):
    lines = ["round  raised  confirmed  fixed  left  on a fix     time"]
    for r in run["rounds"]:
        if r["status"] != "closed":
            continue
        f = r["findings"]
        lines.append(f"{r['n']:>5}  {r['candidates']:>6}  {len(f):>9}  "
                     f"{sum(1 for x in f if x['status'] == 'fixed'):>5}  "
                     f"{sum(1 for x in f if x['status'] in UNFIXED):>4}  "
                     f"{sum(1 for x in f if x['writtenByFixOf']):>8}  {peer.duration(round_seconds(spans, r['n'])):>7}")
    return lines


def time_data(run_dir):
    spans = peer.phase_spans(peer.load_marks(run_dir))
    total = sum(s["seconds"] for s in spans)
    by_phase = {}
    for s in spans:
        by_phase[s["phase"]] = by_phase.get(s["phase"], 0) + s["seconds"]
    rounds, after = {}, {}
    for s in spans:
        phases = after if s["round"] is None else rounds.setdefault(s["round"], {})
        phases[s["phase"]] = phases.get(s["phase"], 0) + s["seconds"]
    return {"total": total, "byPhase": by_phase, "rounds": rounds, "after": after}, spans


def time_lines(run_dir, run):
    data, _ = time_data(run_dir)
    if not data["total"]:
        return []
    d = peer.duration
    lines = [f"time       {d(data['total'])} over {len(data['rounds'])} rounds",
             "           " + "".join(f"{p:>9}" for p in ROUND_PHASES) + "    round"]
    agents = {r["n"]: r.get("agents") or {} for r in run["rounds"]}
    for n, phases in sorted(data["rounds"].items()):
        lines.append(f"  round {n}  " + "".join(f"{d(phases[p]) if p in phases else '-':>9}" for p in ROUND_PHASES)
                     + f"{d(sum(phases.values())):>9}")
        who = [peer.describe_agents(agents.get(n, {}).get("review"), "reviewer", "reviewers"),
               peer.describe_agents(agents.get(n, {}).get("verify"), "verifier", "verifiers")]
        if any(who):
            lines.append("           " + "; ".join(w for w in who if w))
    if data["after"]:
        lines.append("  after    " + ", ".join(f"{p} {d(s)}" for p, s in data["after"].items()))
    share = sorted(data["byPhase"].items(), key=lambda item: -item[1])
    lines.append("  share    " + ", ".join(f"{p} {round(s * 100 / data['total'])}%" for p, s in share))
    return lines


def validate_analysis(analysis, refs):
    if not isinstance(analysis, dict):
        return ["analysis.json must be a JSON object"]
    errors = []
    if not text(analysis.get("verdict")):
        errors.append('"verdict" is required: why the run did not converge')
    causes = analysis.get("causes")
    if not isinstance(causes, list) or not causes:
        return errors + ['"causes" must list at least one cause']
    for i, c in enumerate(causes, 1):
        label = f"causes[{i}]"
        if not isinstance(c, dict):
            errors.append(f"{label} must be an object")
            continue
        if c.get("cause") not in CAUSES:
            errors.append(f'{label}: "cause" must be one of {", ".join(CAUSES)}')
        if c.get("owner") not in OWNERS:
            errors.append(f'{label}: "owner" must be one of {", ".join(OWNERS)}')
        for key in ("title", "explanation", "improvement"):
            if not text(c.get(key)):
                errors.append(f'{label}: "{key}" is required')
        evidence = c.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            errors.append(f'{label}: "evidence" lists the findings it rests on, such as R2-C3')
        else:
            unknown = [r for r in evidence if r not in refs]
            if unknown:
                errors.append(f"{label}: {', '.join(map(str, unknown))} is not a finding of this run")
        where = c.get("where", [])
        if not isinstance(where, list) or not all(text(w) for w in where):
            errors.append(f'{label}: "where" must be a list of paths')
    return errors


def cmd_build(args):
    run_dir, run = load_run(args.run)
    if run["status"] == "running":
        raise ReviewError("The run is not over: close its rounds until `close` says converged or stopped.")
    peer.mark(run_dir, "build")
    errors = []
    report = peer.read_json(run_dir / "report.json", "report")
    if not isinstance(report, dict) or not text(report.get("summary")):
        errors.append('report.json needs a "summary": what the branch does, how the run went, where the code stands')
    analysis = None
    if run["status"] == "not-converged":
        analysis = peer.read_json(run_dir / "analysis.json", "analysis (from the analyst)")
        refs = {f["ref"] for r in run["rounds"] for f in r["findings"]}
        errors += validate_analysis(analysis, refs)
    if errors:
        print("Report rejected:\n- " + "\n- ".join(errors), file=sys.stderr)
        sys.exit(1)

    data, _ = time_data(run_dir)
    keep = ("n", "candidates", "reviewers", "verifiers", "outcomes", "findings", "changed", "agents", "converged")
    pr = run.get("pr")
    page = {
        "title": f"Self-review of {run['branch']}",
        "repo": run["repo"],
        "branch": run["branch"],
        "base": run["base"],
        "baseSha": run["mergeBase"][:10],
        "pr": pr and {"number": pr["number"], "url": pr["url"], "title": pr["title"]},
        "date": datetime.date.today().isoformat(),
        "status": run["status"],
        "maxRounds": run["maxRounds"],
        "summary": report["summary"],
        "rounds": [{k: r.get(k) for k in keep} for r in run["rounds"] if r["status"] == "closed"],
        "hotFiles": run["hotFiles"],
        "analysis": analysis,
        "time": {**data, "rounds": {str(n): p for n, p in data["rounds"].items()}},
        "coverage": run.get("coverage"),
    }
    payload = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    out = TEMPLATE.read_text()
    out = out.replace("__REVIEW_TITLE__", html.escape(page["title"]), 1)
    out = out.replace("__REVIEW_DATA__", payload, 1)
    (run_dir / "self-review.html").write_text(out)
    peer.mark(run_dir, "publish")
    print(f"Wrote {run_dir / 'self-review.html'}  ({run['status']} after {len(page['rounds'])} rounds)")


def cmd_cleanup(args):
    run_dir, run = load_run(args.run)
    if run.get("workspace"):
        peer.remove_worktree(Path(run["workspace"]), Path(run["root"]))
    peer.mark(run_dir, peer.DONE)
    print(f"Removed the review worktree. The run's history and its page stay in {run_dir}")
    _, spans = time_data(run_dir)
    print("\n".join(trend_lines(run, spans)))
    print("\n".join(time_lines(run_dir, run)))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("start")
    p.add_argument("--base")
    p.set_defaults(run_command=cmd_start)
    for name, fn in (("round", cmd_round), ("candidates", cmd_candidates), ("close", cmd_close),
                     ("build", cmd_build), ("cleanup", cmd_cleanup)):
        p = sub.add_parser(name)
        p.add_argument("run")
        p.set_defaults(run_command=fn)
    p = sub.add_parser("phase")
    p.add_argument("run")
    p.add_argument("name", choices=("verify", "fix", "analyze", "write"))
    p.set_defaults(run_command=cmd_phase)
    args = parser.parse_args()
    try:
        args.run_command(args)
    except ReviewError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
