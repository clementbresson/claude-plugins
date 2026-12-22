#!/usr/bin/env python3
"""peer-review: set up a pull request for independent review, gather what the reviewers
found, and render the verified findings as one page.

  review.py prepare [TARGET] [--base REF]  TARGET: PR number, PR URL or branch; none = this branch
  review.py candidates WS                   gather the reviewers' findings into WS/candidates.json
  review.py phase WS NAME                   note that a phase begins (verify, write)
  review.py build WS                        check WS/review.json and the verdicts, write WS/review.html
  review.py cleanup WS                      remove the review worktree (the findings stay), print the time

The code under review is checked out, detached, in WS/code: a git worktree at the PR
head, so reviewers read exactly what would merge and the user's checkout is never
touched. Line positions, code excerpts and links always come from git, never from
the model. `build` refuses a finding that no verifier confirmed, a confirmed issue
that the review leaves out, and a comment placed on a line outside the diff.

Each command notes in WS/timings.json the phase it begins, and `phase` notes the ones no
command begins. `cleanup` prints how long each phase took, and when the reviewers and
verifiers finished, from the times their files were written.

self-review imports this module: it runs the same review on the working tree, round
after round.
"""

import argparse
import datetime
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "template" / "review.html"
LENSES = ("behavior-by-hunk", "behavior-by-flow", "security", "conventions")
KINDS = ("broken", "security", "performance", "rule", "pattern")
SEVERITIES = ("blocker", "major")
VERDICTS = ("confirmed", "refuted", "below-bar")
SIDES = ("new", "old")
SLICE_LINES = 1500        # changed lines per slice; each slice gets every lens
TITLE_MAX = 140
COMMENT_MAX = 600
EXCERPT_AROUND = 3
EXCERPT_MAX = 24
CANDIDATE_FIELDS = ("kind", "severity", "title", "file", "line", "chain", "trigger", "impact", "fix")
TIMINGS = "timings.json"
PHASES = ("prepare", "review", "group", "verify", "write", "build", "publish")
DONE = "done"

NOISE_PATTERNS = [
    (r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lockb?|Cargo\.lock|"
     r"Gemfile\.lock|poetry\.lock|uv\.lock|Pipfile\.lock|composer\.lock|go\.sum|Podfile\.lock|"
     r"packages\.lock\.json|mix\.lock|pubspec\.lock|flake\.lock)$", "lockfile"),
    (r"(^|/)(vendor|node_modules|third_party)/", "vendored"),
    (r"(^|/)(dist|build|out|\.next|coverage)/", "generated"),
    (r"(\.gen\.|_pb2?\.|\.pb\.|_generated\.|\.generated\.|\.min\.(js|css)$|\.map$)", "generated"),
    (r"(\.snap$|(^|/)__snapshots__/)", "snapshot"),
]

# Files that write down how code in a repo is meant to be written.
RULE_NAMES = {
    "claude.md", "agents.md", "gemini.md", "contributing.md", "coding_standards.md",
    "coding-standards.md", "code_style.md", "styleguide.md", "style_guide.md", "conventions.md",
    "architecture.md", ".cursorrules", ".windsurfrules", "copilot-instructions.md",
}
# Instruction files that apply to the folder they sit in, and below.
SCOPED_RULE_NAMES = {"claude.md", "agents.md", "gemini.md", ".cursorrules", ".windsurfrules"}
RULE_DIRS = re.compile(r"(^|/)(\.cursor/rules|\.claude/rules|\.github/instructions|docs?/adrs?|"
                       r"docs?/decisions|docs?/architecture/decisions|adrs?)/")


class ReviewError(Exception):
    pass


def run(args, cwd=None, ok=(0,), env=None):
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, errors="replace",
                          env={**os.environ, **(env or {})})
    if proc.returncode not in ok:
        raise ReviewError(f"{' '.join(args[:4])} … failed:\n{proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def git(*args, cwd=None, ok=(0,), env=None):
    return run(["git", "-c", "core.quotePath=false", *args], cwd=cwd, ok=ok, env=env)


def has_commit(ref, cwd):
    return bool(git("rev-parse", "--verify", "--quiet", ref + "^{commit}", cwd=cwd, ok=(0, 1)).strip())


def read_json(path, what):
    try:
        return json.loads(Path(path).read_text())
    except OSError:
        raise ReviewError(f"Missing {what}: {path}")
    except ValueError as e:
        raise ReviewError(f"{what} is not valid JSON ({path}): {e}")


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def text(value):
    return isinstance(value, str) and bool(value.strip())


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


# ---------------------------------------------------------------- workspace

def repo_root():
    top = git("rev-parse", "--show-toplevel", ok=(0, 128)).strip()
    if not top:
        raise ReviewError("Not inside a git work tree.")
    return Path(top)


def workspace_base(root, folder=".peer-review"):
    """A folder in the main checkout (`.peer-review/` by default), hidden from git through info/exclude."""
    common = (root / git("rev-parse", "--git-common-dir", cwd=root).strip()).resolve()
    base = (common.parent if common.name == ".git" else root) / folder
    exclude = common / "info" / "exclude"
    current = exclude.read_text() if exclude.exists() else ""
    line = f"/{folder}/"
    if line not in current.splitlines():
        exclude.parent.mkdir(exist_ok=True)
        with exclude.open("a") as f:
            f.write(("\n" if current and not current.endswith("\n") else "") + line + "\n")
    return base


def remove_worktree(ws, root):
    code = ws / "code"
    if code.exists():
        git("worktree", "remove", "--force", str(code), cwd=root, ok=(0, 128))
        shutil.rmtree(code, ignore_errors=True)
    git("worktree", "prune", cwd=root, ok=(0, 128))


def remove_workspace(ws, root):
    remove_worktree(ws, root)
    if ws.exists():
        shutil.rmtree(ws)
    if ws.parent.name == ".peer-review" and ws.parent.exists() and not any(ws.parent.iterdir()):
        ws.parent.rmdir()


def load_workspace(path):
    ws = Path(path).resolve()
    ctx = read_json(ws / "context.json", "workspace context (run `prepare` first)")
    return ws, ctx


# ---------------------------------------------------------------- time

def now():
    return datetime.datetime.now().astimezone()


def load_marks(folder):
    path = Path(folder) / TIMINGS
    return json.loads(path.read_text()) if path.exists() else []


def mark(folder, phase, round_number=None, at=None):
    """Note in FOLDER/timings.json that PHASE begins. A phase already under way keeps its start."""
    marks = load_marks(folder)
    if marks and marks[-1]["phase"] == phase and marks[-1].get("round") == round_number:
        return
    entry = {"phase": phase, "at": (at or now()).isoformat(timespec="seconds")}
    if round_number is not None:
        entry["round"] = round_number
    write_json(Path(folder) / TIMINGS, marks + [entry])


def phase_spans(marks):
    """Each phase with its start and length: it lasts until the next mark, and the last one
    until `done` or, while the work goes on, until now."""
    spans = []
    for i, m in enumerate(marks):
        if m["phase"] == DONE:
            break
        start = datetime.datetime.fromisoformat(m["at"])
        end = datetime.datetime.fromisoformat(marks[i + 1]["at"]) if i + 1 < len(marks) else now()
        spans.append({"phase": m["phase"], "round": m.get("round"), "start": start,
                      "seconds": max(0, round((end - start).total_seconds()))})
    return spans


def phase_start(spans, phase, round_number=None):
    return next((s["start"] for s in spans if s["phase"] == phase and s["round"] == round_number), None)


def agent_finishes(paths, start):
    """How long after START each agent's output file was last written, soonest first."""
    if start is None:
        return []
    return sorted(((p.stem, max(0, round(p.stat().st_mtime - start.timestamp()))) for p in paths),
                  key=lambda item: item[1])


def agent_summary(finishes):
    """How many agents, when half of them were done, and which one finished last."""
    if not finishes:
        return None
    return {"count": len(finishes), "half": finishes[(len(finishes) - 1) // 2][1],
            "last": finishes[-1][1], "lastName": finishes[-1][0]}


def duration(seconds):
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


def describe_agents(summary, one, many):
    if not summary:
        return ""
    return (f"{summary['count']} {one if summary['count'] == 1 else many}, half done by "
            f"{duration(summary['half'])}, last ({summary['lastName']}) at {duration(summary['last'])}")


def review_agents(ws, ctx, review_start, verify_start):
    """When the reviewers and the verifiers of a workspace finished, after the start of their phase."""
    reviewers = [ws / "findings" / f"{stem}.json" for stem in reviewer_files(ws, ctx)]
    verifiers = sorted((ws / "verdicts").glob("*.json"))
    return {
        "review": agent_summary(agent_finishes(reviewers, review_start)),
        "verify": agent_summary(agent_finishes(verifiers, verify_start)),
    }


# ---------------------------------------------------------------- resolve the target

PR_URL_RE = re.compile(r"^https?://([^/]+)/([^/]+)/([^/]+)/pull/(\d+)")


def gh_pr(target, root):
    """The PR for TARGET (number, URL or branch; None = current branch), or None if there is none."""
    looks_like_pr = bool(target and (target.isdigit() or PR_URL_RE.match(target)))
    if not shutil.which("gh"):
        if looks_like_pr:
            raise ReviewError("Reviewing a pull request needs the GitHub CLI (gh), which is not installed.")
        return None
    fields = ("number,url,title,body,author,state,isDraft,baseRefName,baseRefOid,"
              "headRefName,headRefOid,closingIssuesReferences")
    proc = subprocess.run(["gh", "pr", "view", *([target] if target else []), "--json", fields],
                          cwd=root, capture_output=True, text=True, errors="replace")
    if proc.returncode != 0:
        if looks_like_pr:
            raise ReviewError(f"gh could not open pull request {target}:\n{proc.stderr.strip()}")
        return None
    return json.loads(proc.stdout)


def remote_for(owner, name, root):
    wanted = f"{owner}/{name}".lower()
    remotes = {}
    for line in git("remote", "-v", cwd=root).splitlines():
        parts = line.split()
        if len(parts) >= 2:
            remotes.setdefault(parts[0], parts[1].lower().removesuffix(".git").removesuffix("/"))
    matches = [r for r, url in remotes.items() if url.endswith(wanted)]
    if "origin" in matches or (not matches and "origin" in remotes):
        return "origin"
    if matches:
        return matches[0]
    if remotes:
        return next(iter(remotes))
    raise ReviewError("This repository has no git remote to fetch the pull request from.")


def fetch_pr(pr, owner, name, root):
    remote = remote_for(owner, name, root)
    head, base = pr["headRefOid"], pr["baseRefOid"]
    attempts = [
        [f"refs/pull/{pr['number']}/head", pr["baseRefName"]],
        [pr["headRefName"], pr["baseRefName"]],
    ]
    for refspecs in attempts:
        if has_commit(head, root) and has_commit(base, root):
            break
        git("fetch", "--no-tags", "--quiet", remote, *refspecs, cwd=root, ok=(0, 1, 128))
    for sha, what in ((head, "head"), (base, "base")):
        if not has_commit(sha, root):
            raise ReviewError(f"Could not fetch the PR {what} commit {sha[:10]} from remote '{remote}'.")
    return remote


def resolve_base(base, root):
    candidates = [base] if base else []
    if not base:
        head = git("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", cwd=root, ok=(0, 1)).strip()
        if head:
            candidates.append(head.removeprefix("refs/remotes/"))
        candidates += ["origin/main", "origin/master", "main", "master"]
    for ref in candidates:
        if has_commit(ref, root):
            return ref
    raise ReviewError("No base branch found. Pass one with --base, e.g. --base develop.")


def linked_issues(pr, root):
    issues = []
    for ref in (pr.get("closingIssuesReferences") or [])[:5]:
        url = ref.get("url")
        if not url:
            continue
        proc = subprocess.run(["gh", "issue", "view", url, "--json", "number,title,body,url"],
                              cwd=root, capture_output=True, text=True, errors="replace")
        if proc.returncode == 0:
            issues.append(json.loads(proc.stdout))
    return issues


def json_pages(raw):
    """gh api --paginate prints one JSON array per page, back to back."""
    items, decoder, i = [], json.JSONDecoder(), 0
    raw = raw.strip()
    while i < len(raw):
        page, i = decoder.raw_decode(raw, i)
        items += page if isinstance(page, list) else [page]
        while i < len(raw) and raw[i].isspace():
            i += 1
    return items


def existing_comments(pr, owner, name, root):
    """What people already said on the PR, so the review can tell a finding is already raised."""
    out = {"inline": [], "conversation": []}
    proc = subprocess.run(["gh", "api", "--paginate", f"repos/{owner}/{name}/pulls/{pr['number']}/comments"],
                          cwd=root, capture_output=True, text=True, errors="replace")
    if proc.returncode == 0:
        for c in json_pages(proc.stdout):
            out["inline"].append({
                "by": (c.get("user") or {}).get("login"), "path": c.get("path"),
                "line": c.get("line") or c.get("original_line"), "side": c.get("side"),
                "body": c.get("body"), "url": c.get("html_url"),
            })
    proc = subprocess.run(["gh", "pr", "view", str(pr["number"]), "--json", "comments,reviews"],
                          cwd=root, capture_output=True, text=True, errors="replace")
    if proc.returncode == 0:
        data = json.loads(proc.stdout)
        for c in (data.get("comments") or []) + (data.get("reviews") or []):
            if text(c.get("body")):
                out["conversation"].append({"by": (c.get("author") or {}).get("login"),
                                            "body": c["body"], "url": c.get("url")})
    return out


# ---------------------------------------------------------------- the diff

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def noise_tag(path):
    for pattern, tag in NOISE_PATTERNS:
        if re.search(pattern, path):
            return tag
    return None


def changed_files(merge_base, head, root):
    out = git("diff", "-M", "--numstat", "-z", merge_base, head, cwd=root)
    status = {}
    parts = git("diff", "-M", "--name-status", "-z", merge_base, head, cwd=root).split("\0")
    i = 0
    while i < len(parts) and parts[i]:
        code = parts[i][0]
        if code in "RC":
            status[parts[i + 2]] = (code, parts[i + 1])
            i += 3
        else:
            status[parts[i + 1]] = (code, None)
            i += 2

    files, fields, i = [], out.split("\0"), 0
    while i < len(fields) and fields[i]:
        added, deleted, path = fields[i].split("\t", 2)
        if path == "":  # rename: the old and new paths follow as their own fields
            path = fields[i + 2]
            i += 3
        else:
            i += 1
        code, old = status.get(path, ("M", None))
        binary = added == "-"
        files.append({
            "path": path, "oldPath": old, "status": code,
            "additions": 0 if binary else int(added), "deletions": 0 if binary else int(deleted),
            "tag": "binary" if binary else noise_tag(path),
        })
    return files


def diff_positions(merge_base, head, root):
    """Per changed file, the lines a review comment can sit on: new side (added or context
    lines) and old side (deleted or context lines), as GitHub allows."""
    positions, path, new_no, old_no = {}, None, 0, 0
    patch = git("diff", "-M", "--no-color", "--no-ext-diff", merge_base, head, cwd=root)
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            path = None
        elif line.startswith("+++ "):
            target = line[4:]
            path = None if target == "/dev/null" else target[2:] if target.startswith("b/") else target
            if path is not None:
                positions[path] = {"new": set(), "old": set()}
        elif line.startswith("--- "):
            continue
        elif line.startswith("@@"):
            m = HUNK_RE.match(line)
            if m:
                old_no, new_no = int(m.group(1)), int(m.group(3))
        elif path is not None and positions.get(path) is not None:
            kind = line[:1]
            if kind == "+":
                positions[path]["new"].add(new_no)
                new_no += 1
            elif kind == "-":
                positions[path]["old"].add(old_no)
                old_no += 1
            elif kind == " ":
                positions[path]["new"].add(new_no)
                positions[path]["old"].add(old_no)
                new_no += 1
                old_no += 1
    return positions


def deleted_file_positions(files, merge_base, root):
    """A deleted file's patch ends on /dev/null: every old line is commentable."""
    out = {}
    for f in files:
        if f["status"] == "D" and not f["tag"]:
            count = len(git("show", f"{merge_base}:{f['path']}", cwd=root, ok=(0, 128)).split("\n"))
            out[f["path"]] = {"new": set(), "old": set(range(1, count + 1))}
    return out


def make_slices(files):
    signal = sorted((f for f in files if not f["tag"]), key=lambda f: f["path"])
    if not signal:
        signal = sorted(files, key=lambda f: f["path"])
    slices, current, size = [], [], 0
    for f in signal:
        lines = f["additions"] + f["deletions"]
        if current and size + lines > SLICE_LINES:
            slices.append((current, size))
            current, size = [], 0
        current.append(f)
        size += lines
    if current:
        slices.append((current, size))
    result = []
    for n, (members, size) in enumerate(slices, 1):
        sid = f"s{n}"
        for f in members:
            f["slice"] = sid
        result.append({"id": sid, "files": [f["path"] for f in members], "changedLines": size})
    return result


def rule_files(head, files, root):
    changed = [f["path"] for f in files if not f["tag"]]
    found = []
    for path in git("ls-tree", "-r", "--name-only", "-z", head, cwd=root).split("\0"):
        name = path.rsplit("/", 1)[-1].lower()
        if name not in RULE_NAMES and not RULE_DIRS.search(path):
            continue
        if noise_tag(path):
            continue
        if name in SCOPED_RULE_NAMES:
            folder = path.rsplit("/", 1)[0] + "/" if "/" in path else ""
            covered = sum(1 for c in changed if c.startswith(folder))
            found.append({"path": path, "scope": folder or "(whole repo)", "changedFilesInScope": covered})
        else:
            found.append({"path": path, "scope": "(whole repo)", "changedFilesInScope": len(changed)})
    return found


def write_slice_patches(ws, slices, merge_base, head, root):
    (ws / "diffs").mkdir()
    for s in slices:
        specs = [":(top,literal)" + p for p in s["files"]]
        patch = git("diff", "-M", "--no-color", "--no-ext-diff", merge_base, head, "--", *specs, cwd=root)
        (ws / "diffs" / f"{s['id']}.patch").write_text(patch)


# ---------------------------------------------------------------- commands

def branch_label(branch):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", branch).strip("-") or "head"


def resolve_target(target, base, root):
    """What to review: the pull request TARGET names, fetched without touching the checkout,
    or else the branch it names (None = the branch checked out here)."""
    pr = gh_pr(target, root)
    if pr:
        m = PR_URL_RE.match(pr["url"])
        owner, name = m.group(2), m.group(3)
        remote = fetch_pr(pr, owner, name, root)
        return {"pr": pr, "owner": owner, "name": name, "head": pr["headRefOid"], "baseSha": pr["baseRefOid"],
                "base": f"{remote}/{pr['baseRefName']}", "label": f"pr-{pr['number']}", "branch": None}
    ref = target or "HEAD"
    if not has_commit(ref, root):
        ref = f"origin/{target}" if target and has_commit(f"origin/{target}", root) else None
    if not ref:
        raise ReviewError(f"'{target}' is neither a pull request nor a branch of this repository.")
    base_label = resolve_base(base, root)
    branch = branch_label(target or git("rev-parse", "--abbrev-ref", "HEAD", cwd=root).strip())
    return {"pr": None, "owner": None, "name": None,
            "head": git("rev-parse", ref + "^{commit}", cwd=root).strip(),
            "baseSha": git("rev-parse", base_label + "^{commit}", cwd=root).strip(),
            "base": base_label, "label": f"branch-{branch}", "branch": branch}


def build_workspace(root, ws, target, mode, commits_tip=None):
    """Rebuild WS from nothing for TARGET: a worktree at its head, the slices and their
    patches, and context.json. COMMITS_TIP is where the listed commits end (default: the head)."""
    head, pr = target["head"], target["pr"]
    merge_base = git("merge-base", target["baseSha"], head, cwd=root, ok=(0, 1)).strip()
    if not merge_base:
        raise ReviewError("The head and the base share no history.")
    files = changed_files(merge_base, head, root)
    if not files:
        raise ReviewError("There is nothing to review: the head adds no change over its base.")

    remove_workspace(ws, root)
    (ws / "findings").mkdir(parents=True)
    (ws / "verdicts").mkdir()
    # Large-file storage would download every tracked binary; reviewers only read text.
    git("worktree", "add", "--detach", "--quiet", str(ws / "code"), head, cwd=root,
        env={"GIT_LFS_SKIP_SMUDGE": "1"})

    slices = make_slices(files)
    write_slice_patches(ws, slices, merge_base, head, root)
    log = git("log", "--reverse", "--format=%h %s", f"{merge_base}..{commits_tip or head}", cwd=root)

    context = {
        "mode": mode,
        "root": str(root),
        "workspace": str(ws),
        "worktree": str(ws / "code"),
        "repo": {"owner": target["owner"], "name": target["name"] or root.name},
        "pr": None if not pr else {
            "number": pr["number"], "url": pr["url"], "title": pr["title"], "body": pr["body"] or "",
            "author": (pr.get("author") or {}).get("login"), "state": pr["state"], "isDraft": pr["isDraft"],
            "baseRef": pr["baseRefName"], "headRef": pr["headRefName"],
        },
        "branch": target["branch"],
        "linkedIssues": linked_issues(pr, root) if pr else [],
        "base": target["base"],
        "baseSha": target["baseSha"],
        "headSha": head,
        "mergeBase": merge_base,
        "commits": [l for l in log.splitlines() if l],
        "files": files,
        "slices": slices,
        "lenses": list(LENSES),
        "ruleFiles": rule_files(head, files, root),
    }
    write_json(ws / "context.json", context)
    if pr:
        write_json(ws / "existing-comments.json", existing_comments(pr, target["owner"], target["name"], root))
    return context


def print_slices(ctx):
    files, slices = ctx["files"], ctx["slices"]
    noise = [f for f in files if f["tag"]]
    print(f"files      {len(files)} changed, {len(noise)} set aside as "
          f"{', '.join(sorted({f['tag'] for f in noise})) or 'noise'}")
    print(f"slices     {len(slices)}  ->  {len(slices) * len(LENSES)} reviewers "
          f"({len(LENSES)} lenses per slice)")
    for s in slices:
        print(f"  {s['id']}  {s['changedLines']:>6} lines  {len(s['files'])} files  "
              f"{s['files'][0]}{' …' if len(s['files']) > 1 else ''}")
    applying = [r for r in ctx["ruleFiles"] if r["changedFilesInScope"]]
    print(f"rules      {len(applying)} rule files apply" + (": " + ", ".join(r["path"] for r in applying[:8])
                                                         + (" …" if len(applying) > 8 else "") if applying else ""))


def cmd_prepare(args):
    started = now()
    root = repo_root()
    target = resolve_target(args.target, args.base, root)
    pr = target["pr"]
    ws = workspace_base(root) / target["label"]
    context = build_workspace(root, ws, target, "pull-request" if pr else "branch")
    mark(ws, "prepare", at=started)
    mark(ws, "review")

    print(f"workspace  {ws}")
    if pr:
        state = " (draft)" if pr["isDraft"] else "" if pr["state"] == "OPEN" else f" ({pr['state'].lower()})"
        print(f"pull request #{pr['number']}{state}  {pr['title']}  by {context['pr']['author']}")
        print(f"             {pr['url']}")
    else:
        print(f"branch     {context['branch']} (no pull request: comments get no GitHub links)")
    print(f"diff       {context['base']} {context['mergeBase'][:10]} .. {target['head'][:10]}  "
          f"{len(context['commits'])} commits")
    if not args.target and not pr and git("status", "--porcelain", cwd=root).strip():
        print("note       uncommitted changes in this checkout are not part of the review")
    print_slices(context)


def check_position(item, positions):
    """Problems with where a finding's comment would sit, or [] when GitHub would take it."""
    path, side = item.get("file"), item.get("side", "new")
    if side not in SIDES:
        return [f'side must be "new" or "old", not {side!r}']
    if path not in positions:
        return [f"{path} is not a changed file of this PR"]
    lines = positions[path][side]
    start, end = item.get("line"), item.get("endLine", item.get("line"))
    if not integer(start) or not integer(end) or end < start:
        return ["line (and endLine) must be positive integers, endLine >= line"]
    outside = [n for n in (start, end) if n not in lines]
    if outside:
        where = "added or unchanged lines of the new file" if side == "new" else "removed or unchanged lines of the old file"
        return [f"{path}:{outside[0]} is outside the diff (a comment must sit on {where} shown in a hunk)"]
    return []


def all_positions(ctx):
    root = ctx["root"]
    positions = diff_positions(ctx["mergeBase"], ctx["headSha"], root)
    positions.update(deleted_file_positions(ctx["files"], ctx["mergeBase"], root))
    return positions


def reviewer_files(ws, ctx):
    """Findings files written by the reviewers proper, as opposed to the lead's own."""
    expected = {f"{lens}-{s['id']}" for s in ctx["slices"] for lens in LENSES}
    return sorted(p.stem for p in (ws / "findings").glob("*.json") if p.stem in expected)


def cmd_candidates(args):
    ws, ctx = load_workspace(args.workspace)
    mark(ws, "group")
    positions = all_positions(ctx)
    expected = [f"{lens}-{s['id']}" for s in ctx["slices"] for lens in LENSES]
    found = sorted(p.stem for p in (ws / "findings").glob("*.json"))
    # Ids already given keep their number, so verdicts written earlier stay valid.
    previous = {}
    if (ws / "candidates.json").exists():
        for c in read_json(ws / "candidates.json", "candidates"):
            previous[(c["source"], c.get("index"))] = c["id"]
    next_number = max((int(i[1:]) for i in previous.values()), default=0) + 1

    problems, candidates = [], []
    for stem in found:
        try:
            items = json.loads((ws / "findings" / f"{stem}.json").read_text())
        except ValueError as e:
            problems.append(f"findings/{stem}.json is not valid JSON: {e}")
            continue
        if not isinstance(items, list):
            problems.append(f"findings/{stem}.json must hold a JSON array")
            continue
        for n, item in enumerate(items, 1):
            missing = [k for k in CANDIDATE_FIELDS if k not in item] if isinstance(item, dict) else ["an object"]
            if missing:
                problems.append(f"findings/{stem}.json item {n} lacks {', '.join(missing)}")
                continue
            cid = previous.get((stem, n))
            if not cid:
                cid = f"C{next_number}"
                next_number += 1
            where = check_position(item, positions)
            candidates.append({"id": cid, "source": stem, "index": n, **item,
                               **({"positionProblem": where[0]} if where else {})})
    candidates.sort(key=lambda c: int(c["id"][1:]))
    write_json(ws / "candidates.json", candidates)

    missing = [e for e in expected if e not in found]
    print(f"{len(candidates)} candidates from {len(found)} findings files "
          f"({len(expected) - len(missing)} of {len(expected)} reviewers) -> {ws / 'candidates.json'}")
    if missing:
        print("no findings file from: " + ", ".join(missing))
    for p in problems:
        print(f"problem: {p}")
    for c in candidates:
        print(f"{c['id']:>4}  {c['source']:<22} {c['kind']:<11} {c['severity']:<7} "
              f"{c['file']}:{c['line']}  {c['title']}")
        if c.get("positionProblem"):
            print(f"      position: {c['positionProblem']}")


def load_verdicts(ws, candidate_ids):
    verdicts, owner, errors = [], {}, []
    for path in sorted((ws / "verdicts").glob("*.json")):
        try:
            v = json.loads(path.read_text())
        except ValueError as e:
            errors.append(f"verdicts/{path.name} is not valid JSON: {e}")
            continue
        ids = v.get("candidates") if isinstance(v, dict) else None
        if not isinstance(ids, list) or not ids:
            errors.append(f'verdicts/{path.name} needs a non-empty "candidates" list')
            continue
        if v.get("verdict") not in VERDICTS:
            errors.append(f'verdicts/{path.name}: "verdict" must be one of {", ".join(VERDICTS)}')
            continue
        for cid in ids:
            if cid not in candidate_ids:
                errors.append(f"verdicts/{path.name} names {cid}, which is not a candidate")
            elif cid in owner:
                errors.append(f"{cid} has two verdicts: verdicts/{owner[cid]} and verdicts/{path.name}")
            else:
                owner[cid] = path.name
        verdicts.append(v)
    for cid in candidate_ids:
        if cid not in owner:
            errors.append(f"{cid} has no verdict: run its verifier")
    return verdicts, errors


def validate_review(review, ctx, candidates, verdicts, positions):
    errors = []
    if not isinstance(review, dict):
        return ["review.json must be a JSON object"]
    if not text(review.get("summary")):
        errors.append('"summary" is required: what the PR does and the verdict, in a few sentences')
    findings = review.get("findings")
    dropped = review.get("dropped", [])
    if not isinstance(findings, list) or not isinstance(dropped, list):
        return errors + ['"findings" (and "dropped", when present) must be lists']

    confirmed = {cid for v in verdicts if v["verdict"] == "confirmed" for cid in v["candidates"]}
    placed = {}
    for where, entries in (("findings", findings), ("dropped", dropped)):
        for n, entry in enumerate(entries, 1):
            label = f"{where}[{n}]"
            ids = entry.get("candidates") if isinstance(entry, dict) else None
            if not isinstance(ids, list) or not ids:
                errors.append(f'{label}: "candidates" must list the candidate ids it comes from')
                continue
            for cid in ids:
                if cid not in confirmed:
                    errors.append(f"{label}: {cid} was not confirmed by a verifier, so it cannot be reported")
                elif cid in placed:
                    errors.append(f"{cid} appears in both {placed[cid]} and {label}")
                else:
                    placed[cid] = label
            if where == "dropped" and not text(entry.get("reason")):
                errors.append(f'{label}: "reason" says why a confirmed issue is left out')
    for cid in sorted(confirmed - placed.keys(), key=lambda c: int(c[1:])):
        errors.append(f"{cid} was confirmed but is neither in findings nor in dropped")

    for n, f in enumerate(findings, 1):
        if not isinstance(f, dict):
            continue
        label = f"findings[{n}]"
        for key in ("title", "trigger", "impact", "fix", "comment"):
            if not text(f.get(key)):
                errors.append(f'{label}: "{key}" is required')
        if f.get("kind") not in KINDS:
            errors.append(f'{label}: "kind" must be one of {", ".join(KINDS)}')
        if f.get("severity") not in SEVERITIES:
            errors.append(f'{label}: "severity" must be one of {", ".join(SEVERITIES)}')
        chain = f.get("chain")
        if not isinstance(chain, list) or len(chain) < 2 or not all(text(s) for s in chain):
            errors.append(f'{label}: "chain" needs at least two steps, from the change to the consequence')
        if text(f.get("title")) and len(f["title"]) > TITLE_MAX:
            errors.append(f"{label}: title is {len(f['title'])} characters, keep it under {TITLE_MAX}")
        if text(f.get("comment")) and len(f["comment"]) > COMMENT_MAX:
            errors.append(f"{label}: comment is {len(f['comment'])} characters, keep it under {COMMENT_MAX}")
        if "checked" in f and not (isinstance(f["checked"], list) and all(text(s) for s in f["checked"])):
            errors.append(f'{label}: "checked" must be a list of sentences')
        raised = f.get("alreadyRaised")
        if raised is not None and not (isinstance(raised, dict) and text(raised.get("url"))):
            errors.append(f'{label}: "alreadyRaised" must be {{"by": login, "url": comment link}}')
        errors += [f"{label}: {p}" for p in check_position(f, positions)]
    return errors


def excerpt(ctx, f):
    side = f.get("side", "new")
    sha = ctx["headSha"] if side == "new" else ctx["mergeBase"]
    content = git("show", f"{sha}:{f['file']}", cwd=ctx["root"], ok=(0, 128))
    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    start, end = f["line"], f.get("endLine", f["line"])
    first = max(1, start - EXCERPT_AROUND)
    last = min(len(lines), end + EXCERPT_AROUND, first + EXCERPT_MAX - 1)
    return [{"n": n, "text": lines[n - 1], "hit": start <= n <= end} for n in range(first, last + 1)]


def github_link(ctx, f):
    if not ctx["pr"]:
        return None
    anchor = hashlib.sha256(f["file"].encode()).hexdigest()
    letter = "R" if f.get("side", "new") == "new" else "L"
    end = f.get("endLine", f["line"])
    lines = f"{letter}{f['line']}" + (f"-{letter}{end}" if end != f["line"] else "")
    return f"{ctx['pr']['url']}/files#diff-{anchor}{lines}"


def cmd_build(args):
    ws, ctx = load_workspace(args.workspace)
    mark(ws, "build")
    candidates = read_json(ws / "candidates.json", "candidates (run `candidates` first)")
    review = read_json(ws / "review.json", "review")
    positions = all_positions(ctx)
    verdicts, errors = load_verdicts(ws, [c["id"] for c in candidates])
    errors += validate_review(review, ctx, candidates, verdicts, positions)
    if errors:
        print("Review rejected:\n- " + "\n- ".join(errors), file=sys.stderr)
        sys.exit(1)

    severity_rank = {s: i for i, s in enumerate(SEVERITIES)}
    kind_rank = {k: i for i, k in enumerate(KINDS)}
    findings = sorted(review["findings"], key=lambda f: (severity_rank[f["severity"]], kind_rank[f["kind"]],
                                                         f["file"], f["line"]))
    scope = ctx["pr"]["url"] if ctx["pr"] else f"{ctx['repo']['name']}:{ctx['branch']}"
    page_findings = []
    for n, f in enumerate(findings, 1):
        page_findings.append({
            **{k: f.get(k) for k in ("kind", "severity", "title", "file", "line", "endLine", "chain",
                                     "trigger", "impact", "fix", "checked", "comment", "alreadyRaised")},
            "number": n,
            "side": f.get("side", "new"),
            "excerpt": excerpt(ctx, f),
            "link": github_link(ctx, f),
            "key": hashlib.sha1(f"{scope}|{f['file']}|{f['line']}|{f['title']}".encode()).hexdigest()[:12],
        })

    by_verdict = {v: 0 for v in VERDICTS}
    for v in verdicts:
        by_verdict[v["verdict"]] += len(v["candidates"])
    reviewers = len(reviewer_files(ws, ctx))
    pr = ctx["pr"]
    title = f"Review of #{pr['number']}: {pr['title']}" if pr else f"Review of {ctx['branch']}"
    page = {
        "title": title,
        "repo": f"{ctx['repo']['owner']}/{ctx['repo']['name']}" if ctx["repo"]["owner"] else ctx["repo"]["name"],
        "pr": pr and {k: pr[k] for k in ("number", "url", "title", "author", "state", "isDraft", "baseRef", "headRef")},
        "branch": ctx["branch"],
        "base": ctx["base"],
        "baseSha": ctx["mergeBase"][:10],
        "headSha": ctx["headSha"][:10],
        "date": datetime.date.today().isoformat(),
        "summary": review["summary"],
        "findings": page_findings,
        "store": hashlib.sha1(scope.encode()).hexdigest()[:10],
        "funnel": {
            "reviewers": reviewers,
            "verifiers": len(verdicts),
            "candidates": len(candidates),
            "confirmed": by_verdict["confirmed"],
            "refuted": by_verdict["refuted"],
            "belowBar": by_verdict["below-bar"],
            "dropped": sum(len(d["candidates"]) for d in review.get("dropped", [])),
            "reported": len(page_findings),
        },
        "coverage": {
            "files": len(ctx["files"]),
            "setAside": sorted({f["tag"] for f in ctx["files"] if f["tag"]}),
            "setAsideCount": sum(1 for f in ctx["files"] if f["tag"]),
            "slices": len(ctx["slices"]),
            "lenses": ctx["lenses"],
            "rules": [r["path"] for r in ctx["ruleFiles"] if r["changedFilesInScope"]],
            "commits": len(ctx["commits"]),
        },
    }
    payload = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    out = TEMPLATE.read_text()
    out = out.replace("__REVIEW_TITLE__", html.escape(title), 1)
    out = out.replace("__REVIEW_DATA__", payload, 1)
    (ws / "review.html").write_text(out)
    mark(ws, "publish")
    counts = {s: sum(1 for f in page_findings if f["severity"] == s) for s in SEVERITIES}
    print(f"Wrote {ws / 'review.html'}  ({counts['blocker']} blocker, {counts['major']} major; "
          f"{len(candidates)} candidates, {by_verdict['confirmed']} confirmed)")


def cmd_phase(args):
    ws, _ = load_workspace(args.workspace)
    mark(ws, args.name)
    print(f"{args.name} begins")


def time_report(ws, ctx):
    """One line per phase: how long it took, its share, and for agent phases when they finished."""
    spans = phase_spans(load_marks(ws))
    if not spans:
        return []
    total = sum(s["seconds"] for s in spans) or 1
    agents = review_agents(ws, ctx, phase_start(spans, "review"),
                           phase_start(spans, "verify") or phase_start(spans, "group"))
    nouns = {"review": ("reviewer", "reviewers"), "verify": ("verifier", "verifiers")}
    lines = [f"time       {duration(total)}"]
    for s in spans:
        about = describe_agents(agents.get(s["phase"]), *nouns[s["phase"]]) if s["phase"] in nouns else ""
        lines.append(f"  {s['phase']:<9} {duration(s['seconds']):>7} {round(s['seconds'] * 100 / total):>4}%"
                     + (f"   {about}" if about else ""))
    return lines


def cmd_cleanup(args):
    ws = Path(args.workspace).resolve()
    if ws.parent.name != ".peer-review":
        raise ReviewError(f"{ws} is not a peer-review workspace.")
    remove_worktree(ws, repo_root())
    mark(ws, DONE)
    print(f"Removed the review worktree. The findings and the page stay in {ws}")
    if (ws / "context.json").exists():
        print("\n".join(time_report(ws, read_json(ws / "context.json", "workspace context"))))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("target", nargs="?")
    p.add_argument("--base")
    p.set_defaults(run=cmd_prepare)
    for name, fn in (("candidates", cmd_candidates), ("build", cmd_build), ("cleanup", cmd_cleanup)):
        p = sub.add_parser(name)
        p.add_argument("workspace")
        p.set_defaults(run=fn)
    p = sub.add_parser("phase")
    p.add_argument("workspace")
    p.add_argument("name", choices=PHASES)
    p.set_defaults(run=cmd_phase)
    args = parser.parse_args()
    try:
        args.run(args)
    except ReviewError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
