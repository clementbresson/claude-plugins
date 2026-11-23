#!/usr/bin/env python3
"""branch-tour: collect a branch's changes from git and render the tour page.

  tour.py files    [--base REF]                           list what changed
  tour.py build    [--base REF] --tour T.json --out P.html validate T.json, render P.html
  tour.py remember URL                                    store the artifact URL for this branch

The diff always comes from git, never from the model. The model's tour JSON
orders, groups and explains, top-down: the overview, a map of the parts of the
codebase the branch touches, then the steps and their files. `build` refuses
it unless every changed file appears exactly once and every file of the story
sits on the map.
"""

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent.parent / "template" / "tour.html"
ROLES = ("main", "side", "chore")
AUDIENCES = ("user", "api", "developer", "ops")
DIAGRAM_TYPES = ("flowchart", "graph", "sequenceDiagram", "classDiagram", "stateDiagram",
                 "stateDiagram-v2", "erDiagram")
PART_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
# Diagram statements that attach links or callbacks; the page adds its own links.
DIAGRAM_LINK_RE = re.compile(r"^(click|link|callback)\s")
MAX_LINES = 3000          # diff lines kept per file
NOISE_MAX_LINES = 300     # diff lines kept for lockfiles and generated files
COLLAPSE_OVER = 400       # changed lines above which a diff starts collapsed
EXPAND_MAX_LINES = 5000   # files longer than this ship without their unchanged lines
SIZE_WARN = 15 * 1024 * 1024

NOISE_PATTERNS = [
    (r"(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|bun\.lockb?|Cargo\.lock|Gemfile\.lock|poetry\.lock|uv\.lock|composer\.lock|go\.sum|Podfile\.lock)$", "lockfile"),
    (r"\.lock$", "lockfile"),
    (r"(^|/)(dist|build|out|\.next|coverage|vendor|node_modules)/", "generated"),
    (r"(\.gen\.|_pb\.|\.pb\.|\.min\.(js|css)$|\.snap$|(^|/)__snapshots__/)", "generated"),
]

LANGS = {
    "ts": "typescript", "tsx": "typescript", "mts": "typescript", "cts": "typescript",
    "js": "javascript", "jsx": "javascript", "mjs": "javascript", "cjs": "javascript",
    "py": "python", "rb": "ruby", "go": "go", "rs": "rust", "java": "java", "kt": "kotlin",
    "swift": "swift", "c": "c", "h": "c", "cpp": "cpp", "cc": "cpp", "hpp": "cpp", "cs": "csharp",
    "php": "php", "sql": "sql", "sh": "bash", "bash": "bash", "zsh": "bash",
    "json": "json", "yml": "yaml", "yaml": "yaml", "toml": "ini", "ini": "ini",
    "css": "css", "scss": "scss", "less": "less", "html": "xml", "xml": "xml", "svg": "xml",
    "vue": "xml", "md": "markdown", "mdx": "markdown", "graphql": "graphql", "gql": "graphql",
    "prisma": "typescript", "dockerfile": "dockerfile",
}


class TourError(Exception):
    pass


def git(*args, ok=(0,)):
    proc = subprocess.run(["git", "-c", "core.quotePath=false", *args],
                          capture_output=True, text=True, errors="replace")
    if proc.returncode not in ok:
        raise TourError(f"git {' '.join(args)} failed:\n{proc.stderr.strip()}")
    return proc.stdout


def resolve_base(base):
    candidates = [base] if base else []
    if not base:
        head = git("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", ok=(0, 1)).strip()
        if head:
            candidates.append(head.removeprefix("refs/remotes/"))
        candidates += ["origin/main", "origin/master", "main", "master"]
    for ref in candidates:
        if git("rev-parse", "--verify", "--quiet", ref + "^{commit}", ok=(0, 1)).strip():
            return ref
    raise TourError("No base branch found. Pass one with --base, e.g. --base develop.")


# ---------------------------------------------------------------- collect

def name_status(merge_base):
    out = git("diff", "-M", "--name-status", "-z", merge_base)
    parts = out.split("\0")
    entries, i = [], 0
    while i < len(parts) and parts[i]:
        status = parts[i]
        if status[0] in "RC":
            entries.append((status[0], parts[i + 1], parts[i + 2]))
            i += 3
        else:
            entries.append((status[0], parts[i + 1], parts[i + 1]))
            i += 2
    return entries


def split_patches(patch_text):
    chunks, current = [], None
    for line in patch_text.split("\n"):
        if line.startswith("diff --git "):
            current = []
            chunks.append(current)
        if current is not None:
            current.append(line)
    return chunks


HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def parse_hunks(lines):
    hunks, binary = [], False
    hunk, old_no, new_no = None, 0, 0
    for line in lines:
        m = HUNK_RE.match(line)
        if m:
            old_no, new_no = int(m.group(1)), int(m.group(3))
            hunk = {"oldStart": old_no, "oldLines": int(m.group(2) or 1),
                    "newStart": new_no, "newLines": int(m.group(4) or 1),
                    "context": m.group(5).strip(), "lines": []}
            hunks.append(hunk)
            continue
        if hunk is None:
            if line.startswith("Binary files ") or line.startswith("GIT binary patch"):
                binary = True
            continue
        if line.startswith("\\"):
            continue  # "\ No newline at end of file"
        kind, text = line[:1], line[1:]
        if kind == "+":
            hunk["lines"].append(["add", None, new_no, text])
            new_no += 1
        elif kind == "-":
            hunk["lines"].append(["del", old_no, None, text])
            old_no += 1
        elif kind == " ":
            hunk["lines"].append(["ctx", old_no, new_no, text])
            old_no += 1
            new_no += 1
    return hunks, binary


def noise_hint(path):
    for pattern, hint in NOISE_PATTERNS:
        if re.search(pattern, path):
            return hint
    return None


def language(path):
    name = os.path.basename(path).lower()
    if name == "dockerfile":
        return "dockerfile"
    return LANGS.get(name.rsplit(".", 1)[-1], "") if "." in name else ""


def cap_hunks(hunks, cap):
    kept, total, truncated = [], 0, False
    for h in hunks:
        if total >= cap:
            truncated = True
            break
        room = cap - total
        if len(h["lines"]) > room:
            h = {**h, "lines": h["lines"][:room]}
            truncated = True
        kept.append(h)
        total += len(h["lines"])
    return kept, truncated


def build_file(status, old_path, path, patch_lines):
    hunks, binary = parse_hunks(patch_lines)
    additions = sum(1 for h in hunks for l in h["lines"] if l[0] == "add")
    deletions = sum(1 for h in hunks for l in h["lines"] if l[0] == "del")
    hint = noise_hint(path)
    kept, truncated = cap_hunks(hunks, NOISE_MAX_LINES if hint else MAX_LINES)
    digest = hashlib.sha1(("\n".join(patch_lines)).encode()).hexdigest()[:16]
    return {
        "path": path,
        "oldPath": old_path if old_path != path else None,
        "status": status,
        "additions": additions,
        "deletions": deletions,
        "binary": binary,
        "hint": hint,
        "lang": language(path),
        "collapsed": bool(hint) or additions + deletions > COLLAPSE_OVER,
        "truncated": truncated,
        "key": "f_" + digest,
        "hunks": kept,
    }


def add_context(f, merge_base, root):
    """Give a modified file what the page needs to hide whitespace and expand unchanged lines.

    `hunksW` is the `git diff -w` view, set only when it differs from the plain diff.
    `lines` is the whole new file, so the page can reveal the lines between hunks.
    """
    if f["status"] not in "MR" or f["binary"] or f["hint"] or not f["hunks"]:
        return
    paths = dict.fromkeys(":(top,literal)" + p for p in (f["oldPath"], f["path"]) if p)
    chunks = split_patches(git("diff", "-w", "-M", "--no-color", "--no-ext-diff",
                               merge_base, "--", *paths))
    if len(chunks) <= 1:
        ws_hunks, _ = parse_hunks(chunks[0]) if chunks else ([], False)
        ws_hunks, ws_truncated = cap_hunks(ws_hunks, MAX_LINES)
        if ws_hunks != f["hunks"] and not ws_truncated:
            f["hunksW"] = ws_hunks

    full = root / f["path"]
    if f["truncated"] or full.is_symlink():
        return
    try:
        lines = full.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return
    if lines[-1] == "":
        lines.pop()
    last = f["hunks"][-1]
    end = last["newStart"] + last["newLines"] - (1 if last["newLines"] else 0)
    if len(lines) <= EXPAND_MAX_LINES and end <= len(lines):
        f["lines"] = lines


def collect(base_arg):
    if not git("rev-parse", "--is-inside-work-tree", ok=(0, 128)).strip() == "true":
        raise TourError("Not inside a git work tree.")
    base = resolve_base(base_arg)
    merge_base = git("merge-base", base, "HEAD").strip()
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()

    entries = name_status(merge_base)
    chunks = split_patches(git("diff", "-M", "--no-color", "--no-ext-diff", merge_base))
    if len(entries) != len(chunks):
        raise TourError(f"git listed {len(entries)} files but produced {len(chunks)} patches.")
    files = [build_file(s, old, new, chunk) for (s, old, new), chunk in zip(entries, chunks)]
    root = Path(git("rev-parse", "--show-toplevel").strip())
    for f in files:
        add_context(f, merge_base, root)

    untracked = [p for p in git("ls-files", "--others", "--exclude-standard", "-z").split("\0") if p]
    for path in untracked:
        patch = git("diff", "--no-index", "--no-color", "--", "/dev/null", path, ok=(0, 1))
        files.append(build_file("A", path, path, patch.split("\n")))
        files[-1]["untracked"] = True

    log = git("log", "--reverse", "--format=%h%x09%s", f"{merge_base}..HEAD")
    commits = [dict(zip(("sha", "subject"), l.split("\t", 1))) for l in log.splitlines() if l]
    dirty = any(True for _ in git("status", "--porcelain").splitlines())
    return {
        "branch": branch,
        "base": base,
        "mergeBase": merge_base[:10],
        "_mergeBaseFull": merge_base,
        "_root": root,
        "head": git("rev-parse", "--short", "HEAD").strip(),
        "repo": root.name,
        "commits": commits,
        "uncommitted": dirty,
        "files": files,
    }


# ---------------------------------------------------------------- remember

def store_path():
    return Path(git("rev-parse", "--git-common-dir").strip()) / "branch-tour.json"


def load_store():
    try:
        return json.loads(store_path().read_text())
    except (OSError, ValueError):
        return {}


# ---------------------------------------------------------------- validate

def text(value):
    return isinstance(value, str) and bool(value.strip())


def integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def validate(tour, data):
    files = data["files"]
    errors = []
    by_path = {f["path"]: f for f in files}
    if tour.get("version") != 2:
        errors.append('"version" must be 2.')
    for key in ("title", "summary", "why", "how"):
        if not text(tour.get(key)):
            errors.append(f'"{key}" must be a non-empty string.')
    groups = tour.get("groups")
    if not isinstance(groups, list) or not groups:
        return errors + ['"groups" must be a non-empty list.']

    errors += validate_visible(tour.get("visible"), len(groups))
    errors += validate_diagrams("overview", tour.get("diagrams"))
    errors += validate_items("glossary", tour.get("glossary"), ("term", "meaning"))
    errors += validate_items("decisions", tour.get("decisions"), ("choice", "why"))

    seen = {}
    story = []  # files of main and side groups, which must sit on the map
    for gi, group in enumerate(groups, 1):
        where = f"group {gi} ({group.get('title', '?')!r})"
        role = group.get("role", "main")
        if role not in ROLES:
            errors.append(f'{where}: "role" must be one of {", ".join(ROLES)}.')
        required = ("title", "description") if role == "chore" else ("title", "context", "description")
        for key in required:
            if not text(group.get(key)):
                errors.append(f'{where}: "{key}" must be a non-empty string.')
        errors += validate_diagrams(where, group.get("diagrams"))
        entries = group.get("files")
        if not isinstance(entries, list) or not entries:
            errors.append(f'{where}: "files" must be a non-empty list.')
            continue
        for entry in entries:
            path = entry.get("path") if isinstance(entry, dict) else None
            if path not in by_path:
                errors.append(f"{where}: {path!r} is not a changed file.")
                continue
            if path in seen:
                errors.append(f"{where}: {path!r} is already in group {seen[path]}.")
            seen[path] = gi
            if role != "chore":
                story.append(by_path[path])
                if not text(entry.get("about")):
                    errors.append(f'{where}: {path}: "about" must say what this file is for.')
            used_by = entry.get("usedBy", [])
            if not isinstance(used_by, list) or not all(text(u) for u in used_by):
                errors.append(f'{where}: {path}: "usedBy" must be a list of non-empty strings.')
            errors += validate_focus(where, entry, by_path[path])

    missing = [p for p in by_path if p not in seen]
    if missing:
        errors.append("Changed files missing from the tour:\n  " + "\n  ".join(missing))
    errors += validate_map(tour.get("map"), story, data)
    return errors


def validate_visible(visible, group_count):
    if not isinstance(visible, list) or not visible:
        return ['"visible" must be a non-empty list: what changes for whom once this is merged.']
    errors = []
    for i, item in enumerate(visible, 1):
        label = f"visible {i}"
        if not isinstance(item, dict):
            errors.append(f"{label}: must be an object.")
            continue
        if item.get("who") not in AUDIENCES:
            errors.append(f'{label}: "who" must be one of {", ".join(AUDIENCES)}.')
        if not text(item.get("change")):
            errors.append(f'{label}: "change" must be a non-empty string.')
        steps = item.get("steps", [])
        if not isinstance(steps, list) or not all(integer(n) and 1 <= n <= group_count for n in steps):
            errors.append(f'{label}: "steps" must list group numbers from 1 to {group_count}.')
    return errors


def validate_items(name, items, keys):
    if items is None:
        return []
    if not isinstance(items, list):
        return [f'"{name}" must be a list.']
    return [f'{name} {i}: "{key}" must be a non-empty string.'
            for i, item in enumerate(items, 1) for key in keys
            if not isinstance(item, dict) or not text(item.get(key))]


def validate_diagrams(where, diagrams):
    if diagrams is None:
        return []
    if not isinstance(diagrams, list):
        return [f'{where}: "diagrams" must be a list.']
    errors = []
    for i, d in enumerate(diagrams, 1):
        label = f"{where}: diagram {i}"
        if not isinstance(d, dict) or not text(d.get("title")) or not text(d.get("mermaid")):
            errors.append(f'{label}: "title" and "mermaid" must be non-empty strings.')
            continue
        lines = [l.strip() for l in d["mermaid"].splitlines() if l.strip() and not l.strip().startswith("%%")]
        kind = lines[0].split()[0] if lines else ""
        if kind not in DIAGRAM_TYPES:
            errors.append(f"{label}: starts with {kind!r}; use one of {', '.join(DIAGRAM_TYPES)}.")
        statements = [part.strip() for l in lines for part in l.split(";")]
        if any(DIAGRAM_LINK_RE.match(st) for st in statements) or "%%{" in d["mermaid"]:
            errors.append(f"{label}: drop click, link and callback statements and %%{{init}}%% directives; "
                          "the page sets colours and links itself.")
    return errors


def covers(paths, file):
    names = {file["path"], file["oldPath"]} - {None}
    return any(n == p.rstrip("/") or n.startswith(p.rstrip("/") + "/") for p in paths for n in names)


def existed_at_base(data, path):
    return subprocess.run(["git", "cat-file", "-e", f"{data['_mergeBaseFull']}:{path.rstrip('/')}"],
                          capture_output=True).returncode == 0


def known_now(path):
    """Whether git sees the path in the working tree: tracked, or untracked and not ignored."""
    return bool(git("ls-files", "--cached", "--others", "--exclude-standard", "--",
                    ":(top,literal)" + path.rstrip("/")).strip())


def repo_relative(path):
    parts = path.rstrip("/").split("/")
    return not path.startswith("/") and "\\" not in path and all(p not in ("", ".", "..") for p in parts)


def validate_map(m, story, data):
    if not isinstance(m, dict) or not isinstance(m.get("areas"), list) or not m["areas"]:
        return ['"map" must hold a non-empty "areas" list: the parts of the codebase this branch lives in.']
    errors, ids, all_paths = [], set(), []
    for ai, area in enumerate(m["areas"], 1):
        where = f"map area {ai} ({area.get('name', '?')!r})" if isinstance(area, dict) else f"map area {ai}"
        if not isinstance(area, dict) or not text(area.get("name")) or not text(area.get("about")):
            errors.append(f'{where}: "name" and "about" must be non-empty strings.')
            continue
        parts = area.get("parts")
        if not isinstance(parts, list) or not parts:
            errors.append(f'{where}: "parts" must be a non-empty list.')
            continue
        for part in parts:
            pid = part.get("id") if isinstance(part, dict) else None
            label = f"{where}: part {pid!r}"
            if not isinstance(pid, str) or not PART_ID_RE.match(pid):
                errors.append(f'{label}: "id" must be lowercase letters, digits and hyphens.')
                continue
            if pid in ids:
                errors.append(f"{label}: id is used twice.")
            ids.add(pid)
            for key in ("name", "about"):
                if not text(part.get(key)):
                    errors.append(f'{label}: "{key}" must be a non-empty string.')
            paths = part.get("paths", [])
            if not isinstance(paths, list) or not all(text(p) for p in paths):
                errors.append(f'{label}: "paths" must be a list of repo paths.')
                continue
            for p in paths:
                if not repo_relative(p):
                    errors.append(f'{label}: path {p!r} must be relative to the repo root, like "src/billing/".')
                elif not existed_at_base(data, p) and not known_now(p):
                    errors.append(f"{label}: path {p!r} is in git neither at the merge base nor in the working tree.")
            all_paths += paths
    links = m.get("links") or []
    if not isinstance(links, list):
        errors.append('"map.links" must be a list.')
        links = []
    for li, link in enumerate(links, 1):
        if not isinstance(link, dict) or link.get("from") not in ids or link.get("to") not in ids:
            errors.append(f'map link {li}: "from" and "to" must be part ids.')
        elif link["from"] == link["to"]:
            errors.append(f"map link {li}: links a part to itself.")
    off_map = [f["path"] for f in story if not covers(all_paths, f)]
    if off_map and ids:
        errors.append("Files of main and side groups that no map part covers (add them to a part's paths):\n  "
                      + "\n  ".join(off_map))
    return errors


def validate_focus(where, entry, file):
    errors = []
    for fi, focus in enumerate(entry.get("focus") or [], 1):
        label = f"{where}: {file['path']} focus {fi}"
        side = focus.get("side", "new")
        start, end = focus.get("start"), focus.get("end", focus.get("start"))
        if side not in ("new", "old"):
            errors.append(f'{label}: "side" must be "new" or "old".')
            continue
        if not integer(start) or not integer(end) or end < start:
            errors.append(f'{label}: "start"/"end" must be integers with end >= start.')
            continue
        if not isinstance(focus.get("note"), str) or not focus["note"].strip():
            errors.append(f'{label}: "note" must be a non-empty string.')
        col = 2 if side == "new" else 1
        shown = {l[col] for h in file["hunks"] for l in h["lines"] if l[col] is not None}
        if not any(n in shown for n in range(start, end + 1)):
            errors.append(f"{label}: {side} lines {start}-{end} are not in the diff "
                          f"(shown {side} lines: {ranges(sorted(shown))}).")
    return errors


def ranges(numbers):
    out, start = [], None
    for i, n in enumerate(numbers):
        if start is None:
            start = n
        if i + 1 == len(numbers) or numbers[i + 1] != n + 1:
            out.append(f"{start}-{n}" if n != start else str(n))
            start = None
    return ", ".join(out) or "none"


def clean(value):
    return value.strip() if isinstance(value, str) else ""


def diagrams(items):
    return [{"title": clean(d["title"]), "mermaid": d["mermaid"].strip(), "caption": clean(d.get("caption"))}
            for d in items or []]


def part_status(part, files, data):
    """external: outside the repo. new: none of its paths existed at the merge base.
    changed: the branch changes files in it. context: shown only to place the change."""
    if not part["paths"]:
        return "external"
    if not any(existed_at_base(data, p) for p in part["paths"]):
        return "new"
    return "changed" if files else "context"


def build_page(tour, data):
    by_path = {f["path"]: f for f in data["files"]}
    groups = [{
        "title": clean(g["title"]),
        "role": g.get("role", "main"),
        "context": clean(g.get("context")),
        "description": clean(g["description"]),
        "diagrams": diagrams(g.get("diagrams")),
        "files": [{**by_path[e["path"]],
                   "about": clean(e.get("about")),
                   "usedBy": [clean(u) for u in e.get("usedBy") or []],
                   "note": clean(e.get("note")),
                   "focus": e.get("focus") or []} for e in g["files"]],
    } for g in tour["groups"]]

    areas = []
    for area in tour["map"]["areas"]:
        parts = []
        for part in area["parts"]:
            paths = [p.strip() for p in part.get("paths") or []]
            hits = [(gi, f) for gi, g in enumerate(groups, 1) for f in g["files"] if covers(paths, f)]
            parts.append({
                "id": part["id"],
                "name": clean(part["name"]),
                "about": clean(part["about"]),
                "paths": paths,
                "status": part_status({"paths": paths}, hits, data),
                "files": [f["key"] for _, f in hits],
                "steps": sorted({gi for gi, _ in hits}),
            })
        areas.append({"name": clean(area["name"]), "about": clean(area["about"]), "parts": parts})
    for gi, g in enumerate(groups, 1):
        g["parts"] = [p["id"] for a in areas for p in a["parts"] if gi in p["steps"]]

    return {
        **{k: v for k, v in data.items() if k != "files" and not k.startswith("_")},
        "title": clean(tour["title"]),
        "summary": clean(tour["summary"]),
        "why": clean(tour["why"]),
        "how": clean(tour["how"]),
        "visible": [{"who": v["who"], "change": clean(v["change"]), "steps": v.get("steps") or []}
                    for v in tour["visible"]],
        "diagrams": diagrams(tour.get("diagrams")),
        "glossary": [{"term": clean(x["term"]), "meaning": clean(x["meaning"]), "path": clean(x.get("path"))}
                     for x in tour.get("glossary") or []],
        "decisions": [{"choice": clean(x["choice"]), "why": clean(x["why"]), "instead": clean(x.get("instead"))}
                      for x in tour.get("decisions") or []],
        "map": {"areas": areas,
                "links": [{"from": l["from"], "to": l["to"], "label": clean(l.get("label"))}
                          for l in tour["map"].get("links") or []]},
        "groups": groups,
    }


# ---------------------------------------------------------------- commands

def cmd_files(args):
    data = collect(args.base)
    previous = load_store().get(data["branch"])
    print(f"branch {data['branch']}  base {data['base']}  merge-base {data['mergeBase']}  "
          f"{len(data['commits'])} commits{'  + uncommitted changes' if data['uncommitted'] else ''}")
    if previous:
        print(f"previous tour {previous}")
    print(f"{len(data['files'])} files\n")
    for f in data["files"]:
        name = f"{f['oldPath']} -> {f['path']}" if f["oldPath"] else f["path"]
        tags = [t for t in (f["hint"], "binary" if f["binary"] else None,
                            "untracked" if f.get("untracked") else None) if t]
        print(f"{f['status']}  +{f['additions']:<5} -{f['deletions']:<5} {name}"
              + (f"  [{', '.join(tags)}]" if tags else ""))


def cmd_build(args):
    data = collect(args.base)
    try:
        tour = json.loads(Path(args.tour).read_text())
    except (OSError, ValueError) as e:
        raise TourError(f"Cannot read {args.tour}: {e}")
    errors = validate(tour, data)
    if errors:
        print("Tour rejected:\n- " + "\n- ".join(errors), file=sys.stderr)
        sys.exit(1)

    page = build_page(tour, data)
    payload = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    out = TEMPLATE.read_text()
    out = out.replace("__TOUR_TITLE__", html.escape(page["title"]), 1)
    out = out.replace("__TOUR_DATA__", payload, 1)
    Path(args.out).write_text(out)

    size = len(out.encode())
    print(f"Wrote {args.out} ({size / 1024:.0f} KB, {len(data['files'])} files, "
          f"{len(page['groups'])} groups)")
    if size > SIZE_WARN:
        print("Warning: page is over 15 MB, close to the 16 MB artifact limit.", file=sys.stderr)


def cmd_remember(args):
    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    store = load_store()
    store[branch] = args.url
    store_path().write_text(json.dumps(store, indent=2) + "\n")
    print(f"Remembered {args.url} for {branch}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("files")
    p.add_argument("--base")
    p.set_defaults(run=cmd_files)
    p = sub.add_parser("build")
    p.add_argument("--base")
    p.add_argument("--tour", required=True)
    p.add_argument("--out", required=True)
    p.set_defaults(run=cmd_build)
    p = sub.add_parser("remember")
    p.add_argument("url")
    p.set_defaults(run=cmd_remember)
    args = parser.parse_args()
    try:
        args.run(args)
    except TourError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
