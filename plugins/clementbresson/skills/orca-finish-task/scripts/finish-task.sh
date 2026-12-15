#!/bin/bash
# Finishes one Orca worktree: squashes its work into one commit on its own branch, rebases that onto the branch the
# main checkout has out, pushes it, updates the main checkout, then removes the worktree through Orca, which runs
# the repo's archive hook. Running it again after any stop picks up from what is already done.
#
# Usage: finish-task.sh show [NAME]
#        finish-task.sh open WORKTREE MESSAGE_FILE
#        finish-task.sh run WORKTREE MESSAGE_FILE
#
# NAME is a worktree's branch, the last part of its branch, its directory name or its path. show prints what a commit
# message needs and the files where the work conflicts with the target, and open puts `run` in a new Orca tab in the
# main checkout. open and run refuse while there are conflicts. run is for a human: it refuses an agent session or a
# terminal-less caller, and does nothing until the human answers y.
#
# Exit codes: 0 ok, 1 stopped partway and the output says what stands, 2 refused or declined with nothing changed.
# Needs bash 3.2, git and orca; no jq, since not every machine has it. Checking conflicts ahead needs git 2.40; an
# older git skips that check, and the rebase still stops on them before anything is pushed.
set -u

# On a terminal, git log would stop in a pager in the middle of the plan.
export GIT_PAGER=cat

refuse() {
  echo "orca-finish-task refused: $1" >&2
  exit 2
}

stop() {
  echo >&2
  echo "orca-finish-task stopped: $1" >&2
  exit 1
}

# First value of a string field in JSON, compact or pretty-printed.
json_string() {
  grep -o "\"$1\"[[:space:]]*:[[:space:]]*\"[^\"]*\"" | head -n 1 | sed 's/.*:[[:space:]]*"//; s/"$//'
}

check_orca() {
  command -v orca >/dev/null 2>&1 || refuse "the orca CLI is not on PATH."
  status=$(orca status --json 2>/dev/null) || refuse "Orca is unreachable: orca status failed. Start it with: orca open"
  printf '%s' "$status" | tr -d '[:space:]' | grep -q '"reachable":true' ||
    refuse "Orca is unreachable: its runtime reports not reachable. Start it with: orca open"
}

# Lines of "path<TAB>branch" for every linked worktree of the repo at $1. The first entry git lists is the main one.
linked_worktrees() {
  git -C "$1" worktree list --porcelain | awk '
    /^worktree / { rows++; path = substr($0, 10); branch = "" }
    /^branch / { branch = substr($0, 19) }
    /^$/ { if (rows > 1) print path "\t" branch }'
}

# Sets worktree, main, branch and target from a path inside a linked worktree.
load() {
  [ -d "$1" ] || refuse "$1 is not a directory."
  worktree=$(cd "$1" && git rev-parse --show-toplevel 2>/dev/null) || refuse "$1 is not inside a git repository."
  worktree=$(cd "$worktree" && pwd -P)
  git_dir=$(cd "$worktree" && cd "$(git rev-parse --git-dir)" && pwd -P)
  common_dir=$(cd "$worktree" && cd "$(git rev-parse --git-common-dir)" && pwd -P)
  [ "$git_dir" != "$common_dir" ] || refuse "$worktree is the main checkout. Only a linked worktree can be finished."
  main=$(dirname "$common_dir")
  # A submodule or a bare repo keeps its git directory elsewhere, so this path may be no checkout of this repo.
  [ "$(git -C "$main" rev-parse --is-inside-work-tree 2>/dev/null)" = true ] &&
    [ "$(cd "$main" && cd "$(git rev-parse --git-common-dir)" 2>/dev/null && pwd -P)" = "$common_dir" ] ||
    refuse "the repo has no main checkout at $main."
  # Not --short, which turns a branch into heads/<name> when a tag has the same name.
  branch=$(git -C "$worktree" symbolic-ref --quiet HEAD) ||
    refuse "$worktree has no branch checked out: it is detached, or a rebase is in progress. Finish that first."
  target=$(git -C "$main" symbolic-ref --quiet HEAD) ||
    refuse "the main checkout has no branch checked out, so there is no target. Check out the target there."
  branch=${branch#refs/heads/}
  target=${target#refs/heads/}
  target_ref=refs/heads/$target
  origin_ref=refs/remotes/origin/$target
  [ "$branch" != "$target" ] || refuse "the worktree and the main checkout are both on $target."
}

# Spelled out, since status.showUntrackedFiles=no would hide work that add -A commits and removal deletes.
worktree_status() {
  git -C "$worktree" status "$1" --untracked-files=normal
}

# Sets target_tip to the commit the work lands on, the newer of local and origin, and base to where the work starts.
# A local target behind origin would count other people's commits as this work.
set_base() {
  if git -C "$worktree" merge-base --is-ancestor "$target_ref" "$origin_ref" 2>/dev/null; then
    target_tip=$origin_ref
    target_tip_name=origin/$target
  else
    target_tip=$target_ref
    target_tip_name=$target
  fi
  base=$(git -C "$worktree" merge-base "$target_tip" HEAD)
}

# The tree add -A would commit, from a copy of the index, so nothing is staged.
tree_to_commit() {
  scratch_index=$(mktemp)
  cp "$(git -C "$worktree" rev-parse --git-path index)" "$scratch_index"
  GIT_INDEX_FILE=$scratch_index git -C "$worktree" add -A >/dev/null 2>&1
  GIT_INDEX_FILE=$scratch_index git -C "$worktree" write-tree
  rm -f "$scratch_index"
}

# Prints the files where the work, uncommitted changes included, conflicts with the target's tip: the ones the rebase
# after the squash would stop on. Changes nothing. Returns 1 when there are some, and 2 when this git can't tell.
files_conflicting_with_target() {
  merged=$(git -C "$worktree" merge-tree --write-tree --name-only --no-messages --merge-base="$base" \
    "$target_tip" "$(tree_to_commit)" 2>/dev/null)
  case $? in
    0) return 0 ;;
    1)
      printf '%s\n' "$merged" | sed 1d
      return 1
      ;;
    *) return 2 ;;
  esac
}

print_conflicts() {
  conflicts=$(files_conflicting_with_target)
  case $? in
    0) echo "conflicts with $target_tip_name: none" ;;
    1)
      echo "CONFLICTS with $target_tip_name, to resolve before finishing. In the worktree, run: git merge $target_tip_name"
      printf '%s\n' "$conflicts" | sed 's/^/  /'
      ;;
    *) echo "conflicts with $target_tip_name: unknown, since checking them ahead needs git 2.40 or later" ;;
  esac
}

# Sets worktree_json, or refuses when Orca does not know the worktree.
check_managed() {
  worktree_json=$(orca worktree show --worktree "path:$worktree" --json 2>/dev/null) ||
    refuse "Orca does not manage $worktree."
}

# Prints a warning when Orca cut the worktree from something other than the target, as with stacked worktrees.
base_warning() {
  base_ref=$(printf '%s' "$worktree_json" | json_string baseRef)
  base_ref=${base_ref#refs/heads/}
  base_ref=${base_ref#refs/remotes/}
  base_ref=${base_ref#origin/}
  if [ -n "$base_ref" ] && [ "$base_ref" != "$target" ]; then
    echo "WARNING: this worktree was cut from $base_ref, not $target. Its squash includes whatever $base_ref has that $target lacks."
  fi
}

# A worker that is still running could write after the squash, and removal would lose that.
check_no_active_worker() {
  workers=$(orca orchestration worker-list --terminal-state active --json 2>/dev/null) ||
    refuse "could not list Orca's active workers, so a worker may still be running here."
  if printf '%s' "$workers" | grep -qF "::$worktree\""; then
    refuse "a supervised worker is still active in $worktree. Wait for its report or stop it first."
  fi
}

show() {
  git -C "$worktree" fetch --quiet origin "$target_ref" 2>/dev/null
  check_managed
  # The agent resolves conflicts in the worktree after this, which must not race a worker still writing there.
  check_no_active_worker
  set_base
  echo "worktree: $worktree"
  echo "branch: $branch"
  echo "target: $target (main checkout: $main)"
  base_warning
  print_conflicts
  echo
  echo "commits since $target:"
  git -C "$worktree" log --format='%h %s' "$base..HEAD"
  echo
  echo "uncommitted, committed too when finishing:"
  worktree_status --short
  echo
  echo "tracked changes against $target:"
  git -C "$worktree" diff --stat "$base"
}

select_worktree() {
  name=$1
  case $name in
    /*)
      load "$name"
      return
      ;;
  esac
  top=$(git rev-parse --show-toplevel 2>/dev/null) || refuse "not inside a git repository."
  git_dir=$(cd "$(git rev-parse --git-dir)" && pwd -P)
  common_dir=$(cd "$(git rev-parse --git-common-dir)" && pwd -P)
  repo=$(dirname "$common_dir")
  if [ -z "$name" ] && [ "$git_dir" != "$common_dir" ]; then
    load "$top"
    return
  fi
  rows=$(linked_worktrees "$repo")
  [ -n "$rows" ] || refuse "this repo has no linked worktree."
  if [ -n "$name" ]; then
    rows=$(printf '%s\n' "$rows" | awk -F '\t' -v name="$name" '{
      n = split($1, dir, "/"); m = split($2, part, "/")
      if ($1 == name || $2 == name || dir[n] == name || part[m] == name) print
    }')
    [ -n "$rows" ] || refuse "no worktree is named $name. See: git worktree list"
  fi
  [ "$(printf '%s\n' "$rows" | wc -l | tr -d ' ')" -eq 1 ] ||
    refuse "more than one worktree fits. Name one of these:
$(printf '%s\n' "$rows" | sed 's/	/  /; s/^/  /')"
  load "$(printf '%s\n' "$rows" | sed 's/	.*//')"
}

# Sets message_file to the absolute path, since git runs from the worktree.
check_message() {
  [ -f "$1" ] && grep -q '[^[:space:]]' "$1" || refuse "the commit message file $1 is missing or empty."
  message_file=$(cd "$(dirname "$1")" && pwd -P)/$(basename "$1")
  case $message_file in
    "$worktree"/*) refuse "the commit message file is inside the worktree, so it would be committed. Move it out." ;;
  esac
}

# Refuses whatever would stop the landing partway, before anything changes. Sets commits_ahead and landed.
preflight() {
  check_orca
  check_managed
  check_no_active_worker
  [ -z "$(git -C "$main" status --porcelain --untracked-files=no)" ] ||
    refuse "the main checkout has uncommitted changes. Commit or discard them first."
  for state in MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD BISECT_LOG rebase-apply; do
    [ ! -e "$(git -C "$worktree" rev-parse --git-path "$state")" ] && continue
    refuse "$worktree has a merge, cherry-pick, revert, bisect or git am in progress. Finish it first."
  done
  # add -A would mark these resolved and push the conflict markers.
  [ -z "$(git -C "$worktree" ls-files -u)" ] || refuse "$worktree has unresolved conflicts. Resolve them first."
  # add -A would commit a nested repo as a link to nothing.
  git -C "$worktree" ls-files -o --exclude-standard | grep -q '/$' &&
    refuse "$worktree has a nested git repository that isn't tracked. Move it out or ignore it first."
  # git status can't see edits under these flags, and removal would delete them.
  git -C "$worktree" ls-files -v | grep -q '^[a-zS]' &&
    refuse "$worktree has files marked skip-worktree or assume-unchanged, or a sparse checkout. Clear that first."
  # git worktree remove always refuses these, and by then the work would have landed.
  git -C "$main" worktree list --porcelain | awk -v path="$worktree" '
    /^worktree / { current = substr($0, 10) }
    /^locked/ && current == path { found = 1 }
    END { exit !found }' && refuse "$worktree is locked. Unlock it first: git worktree unlock"
  git -C "$worktree" submodule status 2>/dev/null | grep -q '^[^-]' &&
    refuse "$worktree has initialised submodules, which git won't remove without force. Land this one by hand."
  git -C "$main" fetch --quiet origin "$target_ref" 2>/dev/null || refuse "could not fetch $target from origin."
  git -C "$main" rev-parse --verify --quiet "$origin_ref" >/dev/null ||
    refuse "origin has no branch $target."
  local_ahead=$(git -C "$main" rev-list --count "$origin_ref..$target_ref")
  local_behind=$(git -C "$main" rev-list --count "$target_ref..$origin_ref")
  if [ "$local_ahead" -gt 0 ] && [ "$local_behind" -gt 0 ]; then
    refuse "local $target and origin/$target have diverged. Reconcile them in the main checkout first."
  fi
  set_base
  conflicts=$(files_conflicting_with_target)
  case $? in
    1)
      refuse "the work conflicts with $target_tip_name in these files:
$(printf '%s\n' "$conflicts" | sed 's/^/  /')
In $worktree, run: git merge $target_tip_name
Resolve the conflicts there, or ask the agent to, commit the merge, then run this command again."
      ;;
    2) echo "Note: this git can't check for conflicts ahead. If there are some, the finish stops before pushing." >&2 ;;
  esac
  landed=false
  if [ -z "$(worktree_status --porcelain)" ] &&
    git -C "$worktree" merge-base --is-ancestor HEAD "$origin_ref"; then
    landed=true
  fi
}

# HEAD and the tree add -A would commit, so nothing is staged yet.
fingerprint() {
  tree_to_commit
  git -C "$worktree" rev-parse HEAD
}

print_plan() {
  terminals=$(orca terminal list --worktree "path:$worktree" --json 2>/dev/null | grep -c '"handle"')
  remote_branch=$(git -C "$main" ls-remote --heads origin "refs/heads/$branch" 2>/dev/null)
  echo
  echo "Finish $branch"
  echo "  worktree: $worktree"
  echo "  target:   $target, in $main"
  base_warning | sed 's/^/  /'
  if $landed; then
    echo
    echo "Nothing to land: origin/$target already has all of this worktree. Only the cleanup runs."
  else
    set_base
    echo
    echo "Squashed commits:"
    git -C "$worktree" log --format='  %h %s' "$base..HEAD"
    if [ -n "$(worktree_status --porcelain)" ]; then
      echo
      echo "Uncommitted work, committed too:"
      worktree_status --short | sed 's/^/  /'
    fi
    echo
    echo "Tracked changes:"
    git -C "$worktree" diff --stat "$base" | sed 's/^/  /'
    echo
    echo "Commit message:"
    sed 's/^/  | /' "$message_file"
    if [ "$local_ahead" -gt 0 ]; then
      echo
      echo "Local $target commits that are not on origin yet, pushed too:"
      git -C "$main" log --format='  %h %s' "$origin_ref..$target_ref"
    fi
  fi
  echo
  echo "This will:"
  $landed || echo "  - squash, push to origin/$target, and update local $target"
  echo "  - run the repo's archive hook, if it has one"
  echo "  - close this worktree's $terminals terminal(s), and delete the worktree and branch $branch"
  [ -z "$remote_branch" ] || echo "  - leave origin/$branch in place. Delete it yourself with: git push origin --delete $branch"
  echo
}

squash() {
  before=$(git -C "$worktree" rev-parse HEAD)
  base=$(git -C "$worktree" merge-base "$target_ref" HEAD)
  git -C "$worktree" add -A || stop "git add failed. Nothing landed."
  git -C "$worktree" reset --quiet --soft "$base" || stop "could not squash. Nothing landed."
  if git -C "$worktree" diff --cached --quiet; then
    echo "▶ the work adds up to no change, so there is no commit"
    return
  fi
  if ! git -C "$worktree" commit --quiet -F "$message_file"; then
    git -C "$worktree" reset --quiet --soft "$before"
    stop "the commit failed, and git says why above. Nothing landed, and the worktree is back at its commits with all its work staged. Fix it and run the same command again."
  fi
  echo "▶ squashed into one commit on $branch (before the squash: $before)"
}

rebase_onto_target() {
  git -C "$worktree" rebase --quiet "$target_ref" >/dev/null && return
  conflicts=$(git -C "$worktree" diff --name-only --diff-filter=U)
  git -C "$worktree" rebase --abort 2>/dev/null
  [ -n "$conflicts" ] || stop "the rebase onto $target failed, and git says why above. Nothing landed. The work is safe as one commit on $branch. Fix it and run this command again."
  stop "the work does not rebase cleanly onto $target. Nothing landed. It is safe as one commit on $branch.
Conflicting files:
$(printf '%s\n' "$conflicts" | sed 's/^/  /')
In $worktree, run: git merge $target
Resolve the conflicts there, or ask the agent to, commit the merge, then run this command again."
}

remove_worktree() {
  if ! removal=$(orca worktree rm --worktree "path:$worktree" --run-hooks --json 2>&1); then
    printf '%s\n' "$removal" >&2
    stop "the work is on $target, but the worktree could not be removed. If the archive hook failed, nothing was removed: fix it and run this command again.
To remove the worktree despite a failed hook, run: orca worktree rm --worktree $(printf %q "path:$worktree") --run-hooks --allow-failed-archive-hook"
  fi
  # Orca may finish the removal in the background.
  waited=0
  while [ -d "$worktree" ] && [ "$waited" -lt 30 ]; do
    sleep 1
    waited=$((waited + 1))
  done
  [ ! -d "$worktree" ] || stop "the work is on $target, but $worktree is still there after 30 seconds. See: orca worktree ps"
  # Orca keeps any branch it cannot prove merged. git branch -d would judge this one against its own upstream, which
  # the squash left behind, so the check is against the target.
  if git -C "$main" show-ref --verify --quiet "refs/heads/$branch"; then
    git -C "$main" merge-base --is-ancestor "refs/heads/$branch" "$target_ref" &&
      git -C "$main" branch -D "$branch" >/dev/null ||
      stop "the worktree is gone, but branch $branch was kept. Delete it with: git branch -D $branch"
  fi
  echo "▶ removed the worktree and branch $branch"
}

run() {
  # An agent's shell is marked, or has no terminal for the question below.
  [ -z "${CLAUDECODE:-}" ] || refuse "only a human finishes a task, and this is a Claude Code session. Run this in a plain terminal."
  { [ -t 0 ] && [ -t 1 ]; } || refuse "only a human finishes a task, and this has no terminal to ask in."
  load "$1"
  check_message "$2"
  here=$(pwd -P)
  case "$here/" in
    "$worktree"/*) refuse "this terminal is inside the worktree it would remove. Run this from the main checkout." ;;
  esac
  case ${ORCA_WORKTREE_ID:-} in
    *"::$worktree") refuse "this terminal belongs to the worktree it would remove. Run this from the main checkout." ;;
  esac
  preflight

  planned=$(fingerprint)
  print_plan
  printf 'Go ahead? [y/N] '
  read -r answer
  case $answer in
    y | Y | yes) ;;
    *)
      echo "Nothing changed."
      exit 2
      ;;
  esac
  # The answer can come long after the plan, and it only covers what the plan showed.
  [ "$(fingerprint)" = "$planned" ] || refuse "the worktree changed after the plan was shown. Nothing changed. Run this command again for a new plan."

  if [ "$local_behind" -gt 0 ]; then
    git -C "$main" merge --quiet --ff-only "$origin_ref" || stop "could not update local $target from origin, likely an untracked file in the way. Clear that and run this command again."
    echo "▶ updated local $target from origin"
  fi
  if ! $landed; then
    squash
    rebase_onto_target
    if [ "$(git -C "$worktree" rev-parse HEAD)" = "$(git -C "$worktree" rev-parse "$origin_ref")" ]; then
      echo "▶ origin/$target already has this work, so there is nothing to push"
    else
      git -C "$worktree" push --quiet origin "HEAD:$target_ref" ||
        stop "the push to origin/$target failed. Nothing landed. If $target moved, run this command again. If origin protects $target, land the work through a pull request instead."
      echo "▶ pushed to origin/$target"
    fi
  fi
  git -C "$main" merge --quiet --ff-only "refs/heads/$branch" ||
    stop "the work is on origin/$target, but local $target could not take it, likely an untracked file in the way. Clear that and run this command again."
  echo "▶ updated local $target"
  remove_worktree
  echo
  echo "Done: $target is at $(git -C "$main" log -1 --format='%h %s')"
}

open_tab() {
  load "$1"
  check_message "$2"
  preflight
  script=$(cd "$(dirname "$0")" && pwd -P)/$(basename "$0")
  command=$(printf 'bash %q run %q %q' "$script" "$worktree" "$message_file")
  if orca terminal create --worktree "path:$main" --title "Finish $(basename "$worktree")" --focus --command "$command" --json >/dev/null 2>&1; then
    echo "opened: a new tab in the main checkout shows the plan and waits for the user's answer."
    echo "command: $command"
  else
    echo "not opened: orca terminal create failed. The user can run this in a plain terminal outside the worktree:" >&2
    echo "$command" >&2
    exit 1
  fi
}

case ${1:-} in
  show)
    [ "$#" -le 2 ] || refuse "usage: finish-task.sh show [NAME]"
    check_orca
    select_worktree "${2:-}"
    show
    ;;
  open)
    [ "$#" -eq 3 ] || refuse "usage: finish-task.sh open WORKTREE MESSAGE_FILE"
    open_tab "$2" "$3"
    ;;
  run)
    [ "$#" -eq 3 ] || refuse "usage: finish-task.sh run WORKTREE MESSAGE_FILE"
    run "$2" "$3"
    ;;
  *)
    refuse "usage: finish-task.sh show [NAME] | open WORKTREE MESSAGE_FILE | run WORKTREE MESSAGE_FILE"
    ;;
esac
