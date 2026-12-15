#!/bin/bash
# Tests finish-task.sh against a stub orca and real temporary git repos, in a real pseudo-terminal.
# Usage: bash tests/finish-task.test.sh
set -u

here=$(cd "$(dirname "$0")" && pwd -P)
script="$here/../scripts/finish-task.sh"
root=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$root"' EXIT
failures=0
count=0
python=$(command -v python3)

# Only these tools are on PATH, so a real orca on this machine can't leak in.
tools="$root/tools"
stub="$root/stub"
mkdir -p "$tools" "$stub"
for tool in git grep sed tr head cat dirname basename mktemp awk wc sleep cp rm; do
  ln -s "$(command -v "$tool")" "$tools/$tool"
done

# This machine's git config, such as commit signing, stays out of the tests.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t

# Runs a command on a pseudo-terminal, as a human's shell would, feeding it stdin.
cat >"$root/pty_run.py" <<'EOF'
import os, pty, sys
sys.exit(os.waitstatus_to_exitcode(pty.spawn(sys.argv[1:])))
EOF

# Logs each call as one line per argument, closed by END. Behavior comes from STUB_* variables.
cat >"$stub/orca" <<'EOF'
#!/bin/bash
{ for arg in "$@"; do printf '%s\n' "$arg"; done; echo END; } >>"$STUB_LOG"
case "$1 ${2:-}" in
  "status --json")
    [ -z "${STUB_STATUS_FAIL:-}" ] || exit 1
    printf '{"result":{"runtime":{"reachable":true}}}\n'
    ;;
  "worktree show")
    [ -z "${STUB_UNMANAGED:-}" ] || exit 1
    printf '{"result":{"worktree":{"baseRef":"%s"}}}\n' "${STUB_BASE_REF:-origin/main}"
    ;;
  "orchestration worker-list")
    [ -z "${STUB_WORKER_LIST_FAIL:-}" ] || exit 1
    printf '{"result":{"workers":[{"resource":{"worktreeId":"repo::%s"}}]}}\n' "${STUB_ACTIVE_WORKER:-/none}"
    ;;
  "terminal list")
    [ -z "${STUB_DURING_PLAN:-}" ] || /bin/bash -c "$STUB_DURING_PLAN" >/dev/null 2>&1
    printf '{"result":{"terminals":[{"handle":"term_1"}]}}\n'
    ;;
  "terminal create")
    [ -z "${STUB_CREATE_FAIL:-}" ] || exit 1
    ;;
  "worktree rm")
    if [ -n "${STUB_RM_FAIL:-}" ]; then
      echo '{"error":{"code":"worktree_archive_hook_failed"}}'
      exit 1
    fi
    # As Orca does: a plain removal, which keeps a branch with unproven work.
    path=${4#path:}
    git -C "$path/.." --git-dir="$(git -C "$path" rev-parse --git-common-dir)" worktree remove "$path" || exit 1
    ;;
esac
exit 0
EOF
chmod +x "$stub/orca"

pass() { count=$((count + 1)); echo "ok   $1"; }
fail() { count=$((count + 1)); failures=$((failures + 1)); echo "FAIL $1: $2"; }
check() { if [ "$2" = "$3" ]; then pass "$1"; else fail "$1" "got '$2', want '$3'"; fi; }

# A bare origin with one file, a clone as the main checkout, and a linked worktree on branch work.
new_repo() {
  dir="$root/$1"
  git init --quiet --bare "$dir/origin.git"
  git -C "$dir/origin.git" symbolic-ref HEAD refs/heads/main
  git init --quiet "$dir/seed"
  git -C "$dir/seed" symbolic-ref HEAD refs/heads/main
  printf 'one\n' >"$dir/seed/file.txt"
  printf 'ignored/\n' >"$dir/seed/.gitignore"
  git -C "$dir/seed" add -A
  git -C "$dir/seed" commit --quiet -m one
  git -C "$dir/seed" remote add origin "$dir/origin.git"
  git -C "$dir/seed" push --quiet origin main
  git -C "$dir/seed" branch --quiet --set-upstream-to=origin/main main
  git clone --quiet "$dir/origin.git" "$dir/main"
  git -C "$dir/main" worktree add --quiet -b work "$dir/wt"
  echo "$dir"
}

commit_in() {
  printf '%s\n' "$3" >"$1/$2"
  git -C "$1" add -A
  git -C "$1" commit --quiet -m "$4"
}

# Moves origin/main ahead of everyone's copy.
advance_origin() {
  git -C "$1/seed" pull --quiet --ff-only
  commit_in "$1/seed" "$2" "$3" "$4"
  git -C "$1/seed" push --quiet origin main
}

export STUB_LOG="$root/calls.log"
message="$root/message.txt"
printf 'Add the thing\n\nBecause "reasons" and $HOME.\n' >"$message"

# Runs the script as a human from a directory, answering y unless ANSWER says otherwise. Sets out and code.
human() {
  from=$1
  shift
  : >"$STUB_LOG"
  out=$(cd "$from" && printf '%s\n' "${ANSWER:-y}" | env -u CLAUDECODE PATH="$stub:$tools" "$python" "$root/pty_run.py" /bin/bash "$script" "$@" 2>&1)
  code=$?
}

# Runs the script the way an agent's shell does: no terminal, and CLAUDECODE only if the caller exported it.
agent() {
  from=$1
  shift
  : >"$STUB_LOG"
  out=$(cd "$from" && PATH="$stub:$tools" /bin/bash "$script" "$@" </dev/null 2>&1)
  code=$?
}

refused() {
  label=$1
  expected=$2
  if [ "$code" -ne 2 ]; then fail "$label" "exit $code, want 2: $out"; return; fi
  case $out in
    *"$expected"*) ;;
    *) fail "$label" "output lacks '$expected': $out"; return ;;
  esac
  if grep -q '^rm$' "$STUB_LOG"; then fail "$label" "worktree rm ran"; return; fi
  pass "$label"
}

# The human guard
repo=$(new_repo guard)
CLAUDECODE=1 agent "$repo/main" run "$repo/wt" "$message"
refused "run refuses a Claude Code session" "this is a Claude Code session"

(export CLAUDECODE=1; cd "$repo/main" && printf 'y\n' | PATH="$stub:$tools" "$python" "$root/pty_run.py" /bin/bash "$script" run "$repo/wt" "$message" >"$root/out" 2>&1)
code=$?; out=$(cat "$root/out")
refused "run refuses Claude Code even on a terminal" "this is a Claude Code session"

out=$(cd "$repo/main" && printf 'y\n' | env -u CLAUDECODE PATH="$stub:$tools" /bin/bash "$script" run "$repo/wt" "$message" 2>&1); code=$?
refused "run refuses a caller with no terminal" "no terminal to ask in"
check "no refused run changed the branch" "$(git -C "$repo/wt" rev-parse work)" "$(git -C "$repo/main" rev-parse main)"

# Refusals, with nothing changed
human "$repo/wt" run "$repo/wt" "$message"
refused "refuses from inside the worktree" "inside the worktree"

ORCA_WORKTREE_ID="repo::$repo/wt"; export ORCA_WORKTREE_ID
human "$repo/main" run "$repo/wt" "$message"
refused "refuses from a terminal the removal would close" "belongs to the worktree"
unset ORCA_WORKTREE_ID

human "$repo/main" run "$repo/main" "$message"
refused "refuses the main checkout" "is the main checkout"

human "$repo/main" run "$repo/wt" "$root/nope.txt"
refused "refuses a missing message" "missing or empty"

printf '  \n\n' >"$root/blank.txt"
human "$repo/main" run "$repo/wt" "$root/blank.txt"
refused "refuses a blank message" "missing or empty"

STUB_STATUS_FAIL=1; export STUB_STATUS_FAIL
human "$repo/main" run "$repo/wt" "$message"
refused "refuses when Orca is unreachable" "unreachable"
unset STUB_STATUS_FAIL

STUB_UNMANAGED=1; export STUB_UNMANAGED
human "$repo/main" run "$repo/wt" "$message"
refused "refuses a worktree Orca does not manage" "does not manage"
unset STUB_UNMANAGED

STUB_ACTIVE_WORKER="$repo/wt"; export STUB_ACTIVE_WORKER
human "$repo/main" run "$repo/wt" "$message"
refused "refuses while a worker is active there" "still active"
unset STUB_ACTIVE_WORKER

STUB_WORKER_LIST_FAIL=1; export STUB_WORKER_LIST_FAIL
human "$repo/main" run "$repo/wt" "$message"
refused "refuses when workers can't be listed" "could not list"
unset STUB_WORKER_LIST_FAIL

printf 'dirty\n' >"$repo/main/file.txt"
human "$repo/main" run "$repo/wt" "$message"
refused "refuses a dirty main checkout" "uncommitted changes"
git -C "$repo/main" checkout --quiet file.txt

git -C "$repo/wt" checkout --quiet --detach
human "$repo/main" run "$repo/wt" "$message"
refused "refuses a detached worktree" "no branch checked out"
git -C "$repo/wt" checkout --quiet work

git -C "$repo/main" checkout --quiet --detach
human "$repo/main" run "$repo/wt" "$message"
refused "refuses a detached main checkout" "no target"
git -C "$repo/main" checkout --quiet main

touch "$(git -C "$repo/wt" rev-parse --git-path MERGE_HEAD)"
human "$repo/main" run "$repo/wt" "$message"
refused "refuses a merge in progress" "in progress"
rm "$(git -C "$repo/wt" rev-parse --git-path MERGE_HEAD)"

div=$(new_repo diverged)
advance_origin "$div" other.txt x "on origin"
commit_in "$div/main" local.txt y "only local"
human "$div/main" run "$div/wt" "$message"
refused "refuses a diverged target" "have diverged"

gone=$(new_repo gone)
rm -rf "$gone/origin.git"
human "$gone/main" run "$gone/wt" "$message"
refused "refuses when the fetch fails" "could not fetch"

# Declining changes nothing, and the plan names what would happen
repo=$(new_repo decline)
commit_in "$repo/wt" a.txt a "first"
printf 'loose\n' >"$repo/wt/loose.txt"
head_before=$(git -C "$repo/wt" rev-parse HEAD)
ANSWER=n human "$repo/main" run "$repo/wt" "$message"
check "declining exits 2" "$code" 2
check "declining keeps the commits" "$(git -C "$repo/wt" rev-parse HEAD)" "$head_before"
check "declining keeps the work unstaged" "$(git -C "$repo/wt" status --short loose.txt)" "?? loose.txt"
case $out in
  *'first'*'loose.txt'*'Add the thing'*'push to origin/main'*'archive hook'*'1 terminal'*) pass "the plan shows commits, loose work, message and effects" ;;
  *) fail "the plan shows commits, loose work, message and effects" "$out" ;;
esac

# The whole flow: commits, staged, modified and untracked work become one commit everywhere
repo=$(new_repo happy)
commit_in "$repo/wt" a.txt a "first"
commit_in "$repo/wt" b.txt b "second"
printf 'changed\n' >"$repo/wt/file.txt"
printf 'staged\n' >"$repo/wt/staged.txt"
git -C "$repo/wt" add staged.txt
printf 'loose\n' >"$repo/wt/loose.txt"
mkdir "$repo/wt/ignored"
printf 'build\n' >"$repo/wt/ignored/out"
human "$repo/main" run "$repo/wt" "$message"
check "finishes with exit 0" "$code" 0
check "adds one commit to origin" "$(git -C "$repo/origin.git" rev-list --count main)" 2
check "keeps the message exactly" "$(git -C "$repo/origin.git" log -1 --format=%B main)" "$(cat "$message")"
check "updates the local target" "$(git -C "$repo/main" rev-parse main)" "$(git -C "$repo/origin.git" rev-parse main)"
check "updates the main checkout's files" "$(cat "$repo/main/file.txt"; cat "$repo/main/loose.txt"; cat "$repo/main/staged.txt"; cat "$repo/main/a.txt")" "changed
loose
staged
a"
check "leaves ignored files out of the commit" "$(git -C "$repo/main" ls-files ignored)" ""
if [ -d "$repo/wt" ]; then fail "removes the worktree" "still there"; else pass "removes the worktree"; fi
if git -C "$repo/main" show-ref --verify --quiet refs/heads/work; then fail "deletes the branch" "still there"; else pass "deletes the branch"; fi
if grep -qx 'rm' "$STUB_LOG" && grep -qx -- '--run-hooks' "$STUB_LOG" && ! grep -qx -- '--force' "$STUB_LOG"; then
  pass "removes through Orca, with hooks and without force"
else
  fail "removes through Orca, with hooks and without force" "$(cat "$STUB_LOG")"
fi

# origin moved: the target follows, and history stays linear
repo=$(new_repo moved)
commit_in "$repo/wt" a.txt a "first"
advance_origin "$repo" other.txt x "on origin"
human "$repo/main" run "$repo/wt" "$message"
check "lands on a moved target" "$code" 0
check "keeps history linear" "$(git -C "$repo/origin.git" rev-list --merges --count main)" 0
check "lands on top of origin's commit" "$(git -C "$repo/origin.git" log -2 --format=%s main | tr '\n' ,)" "Add the thing,on origin,"
check "the local target has both" "$(git -C "$repo/main" rev-parse main)" "$(git -C "$repo/origin.git" rev-parse main)"

# Local target commits not on origin are named, then pushed
repo=$(new_repo ahead)
commit_in "$repo/main" local.txt y "only local"
commit_in "$repo/wt" a.txt a "first"
human "$repo/main" run "$repo/wt" "$message"
check "lands with a local target ahead" "$code" 0
case $out in
  *'not on origin yet'*'only local'*) pass "the plan names local commits it will push" ;;
  *) fail "the plan names local commits it will push" "$out" ;;
esac
check "pushes the local commits too" "$(git -C "$repo/origin.git" log -2 --format=%s main | tr '\n' ,)" "Add the thing,only local,"

# Conflicts with the target, uncommitted work included, are found before anything changes
repo=$(new_repo conflict)
commit_in "$repo/wt" file.txt mine "first"
printf 'loose mine\n' >"$repo/wt/new.txt"
advance_origin "$repo" file.txt theirs "on origin"
advance_origin "$repo" new.txt "loose theirs" "also on origin"
agent "$repo/wt" show
case "$code:$out" in
  0:*'CONFLICTS with origin/main'*'git merge origin/main'*'  file.txt'*'  new.txt'*) pass "show names the conflicting files, uncommitted ones too" ;;
  *) fail "show names the conflicting files, uncommitted ones too" "exit $code: $out" ;;
esac
origin_before=$(git -C "$repo/origin.git" rev-parse main)
head_before=$(git -C "$repo/wt" rev-parse HEAD)
human "$repo/main" run "$repo/wt" "$message"
refused "run refuses conflicts" "conflicts with origin/main in these files"
case $out in
  *'Go ahead'*) fail "run refuses conflicts before asking" "$out" ;;
  *'file.txt'*'new.txt'*'git merge origin/main'*) pass "run refuses conflicts before asking" ;;
  *) fail "run refuses conflicts before asking" "$out" ;;
esac
check "refused conflicts push nothing" "$(git -C "$repo/origin.git" rev-parse main)" "$origin_before"
check "refused conflicts keep the commits" "$(git -C "$repo/wt" rev-parse HEAD)" "$head_before"
check "refused conflicts keep the work unstaged" "$(git -C "$repo/wt" status --short new.txt)" "?? new.txt"
agent "$repo/main" open "$repo/wt" "$message"
refused "open refuses conflicts" "conflicts with origin/main"
if grep -qx 'create' "$STUB_LOG"; then fail "open opens no tab on conflicts" "create ran"; else pass "open opens no tab on conflicts"; fi

# Resolved as the skill says: commit the loose work, merge the target in, resolve, commit
git -C "$repo/wt" add -A
git -C "$repo/wt" commit --quiet -m "loose"
git -C "$repo/wt" merge --quiet origin/main >/dev/null 2>&1
printf 'both\n' >"$repo/wt/file.txt"
printf 'loose both\n' >"$repo/wt/new.txt"
git -C "$repo/wt" add -A
git -C "$repo/wt" commit --quiet --no-edit
agent "$repo/wt" show
case "$code:$out" in
  0:*'conflicts with origin/main: none'*) pass "show reports no conflicts once merged" ;;
  *) fail "show reports no conflicts once merged" "exit $code: $out" ;;
esac
human "$repo/main" run "$repo/wt" "$message"
check "finishes once the conflicts are resolved" "$code" 0
check "the resolution lands" "$(git -C "$repo/origin.git" show main:file.txt; git -C "$repo/origin.git" show main:new.txt)" "both
loose both"
check "a merged-in target lands as one commit on top" "$(git -C "$repo/origin.git" log --format=%s main | tr '\n' ,)" "Add the thing,also on origin,on origin,one,"

# Should the target move after the check, a conflict still lands nothing; merging it in and running again finishes
repo=$(new_repo race)
commit_in "$repo/wt" file.txt mine "first"
commit_in "$repo/wt" a.txt a "second"
origin_before=$(git -C "$repo/origin.git" rev-parse main)
STUB_DURING_PLAN="printf 'theirs\n' >'$repo/main/file.txt' && git -C '$repo/main' commit --quiet -am 'local'"
export STUB_DURING_PLAN
human "$repo/main" run "$repo/wt" "$message"
unset STUB_DURING_PLAN
check "a late conflict stops with exit 1" "$code" 1
case $out in
  *'does not rebase cleanly'*'file.txt'*'git merge main'*) pass "a late conflict names the file and the way out" ;;
  *) fail "a late conflict names the file and the way out" "$out" ;;
esac
check "a late conflict pushes nothing" "$(git -C "$repo/origin.git" rev-parse main)" "$origin_before"
check "a late conflict leaves a clean worktree" "$(git -C "$repo/wt" status --porcelain)" ""
check "a late conflict leaves one commit" "$(git -C "$repo/wt" rev-list --count main..work)" 1
human "$repo/main" run "$repo/wt" "$message"
refused "running again names the conflict with the local target" "conflicts with main in these files"
git -C "$repo/wt" merge --quiet main >/dev/null 2>&1
printf 'both\n' >"$repo/wt/file.txt"
git -C "$repo/wt" add file.txt
git -C "$repo/wt" commit --quiet --no-edit
human "$repo/main" run "$repo/wt" "$message"
check "running again after a late conflict finishes" "$code" 0
check "the late resolution lands" "$(git -C "$repo/origin.git" show main:file.txt)" "both"
check "the late resolution keeps history linear" "$(git -C "$repo/origin.git" rev-list --merges --count main)" 0

# A failing git hook restores the commits and keeps the work
repo=$(new_repo githook)
commit_in "$repo/wt" a.txt a "first"
printf 'loose\n' >"$repo/wt/loose.txt"
head_before=$(git -C "$repo/wt" rev-parse HEAD)
hooks=$(git -C "$repo/main" rev-parse --git-path hooks)
case $hooks in /*) ;; *) hooks="$repo/main/$hooks" ;; esac
printf '#!/bin/bash\nexit 1\n' >"$hooks/pre-commit"
chmod +x "$hooks/pre-commit"
human "$repo/main" run "$repo/wt" "$message"
check "a failed commit stops with exit 1" "$code" 1
check "a failed commit restores the commits" "$(git -C "$repo/wt" rev-parse HEAD)" "$head_before"
check "a failed commit keeps the work" "$(git -C "$repo/wt" status --short loose.txt)" "A  loose.txt"
rm "$hooks/pre-commit"
human "$repo/main" run "$repo/wt" "$message"
check "running again after a failed commit finishes" "$code" 0

# A rejected push leaves the local target alone
repo=$(new_repo rejected)
commit_in "$repo/wt" a.txt a "first"
printf '#!/bin/bash\nexit 1\n' >"$repo/origin.git/hooks/pre-receive"
chmod +x "$repo/origin.git/hooks/pre-receive"
main_before=$(git -C "$repo/main" rev-parse main)
human "$repo/main" run "$repo/wt" "$message"
check "a rejected push stops with exit 1" "$code" 1
check "a rejected push leaves the local target" "$(git -C "$repo/main" rev-parse main)" "$main_before"
if [ -d "$repo/wt" ]; then pass "a rejected push keeps the worktree"; else fail "a rejected push keeps the worktree" "gone"; fi
rm "$repo/origin.git/hooks/pre-receive"
human "$repo/main" run "$repo/wt" "$message"
check "running again after a rejected push finishes" "$code" 0
check "the second run still makes one commit" "$(git -C "$repo/origin.git" rev-list --count main)" 2

# A failed archive hook keeps the worktree; running again only cleans up
repo=$(new_repo archive)
commit_in "$repo/wt" a.txt a "first"
STUB_RM_FAIL=1; export STUB_RM_FAIL
human "$repo/main" run "$repo/wt" "$message"
unset STUB_RM_FAIL
check "a failed removal stops with exit 1" "$code" 1
case $out in
  *'worktree_archive_hook_failed'*'allow-failed-archive-hook'*) pass "a failed removal shows the error and the way past it" ;;
  *) fail "a failed removal shows the error and the way past it" "$out" ;;
esac
check "a failed removal has still landed" "$(git -C "$repo/origin.git" rev-list --count main)" 2
if [ -d "$repo/wt" ]; then pass "a failed removal keeps the worktree"; else fail "a failed removal keeps the worktree" "gone"; fi
landed_head=$(git -C "$repo/origin.git" rev-parse main)
human "$repo/main" run "$repo/wt" "$message"
check "running again after a failed removal finishes" "$code" 0
case $out in
  *'Nothing to land'*) pass "running again says there is nothing to land" ;;
  *) fail "running again says there is nothing to land" "$out" ;;
esac
check "running again pushes nothing new" "$(git -C "$repo/origin.git" rev-parse main)" "$landed_head"
if [ -d "$repo/wt" ]; then fail "running again removes the worktree" "still there"; else pass "running again removes the worktree"; fi

# Plan warnings
repo=$(new_repo warnings)
commit_in "$repo/wt" a.txt a "first"
git -C "$repo/wt" push --quiet origin work
STUB_BASE_REF=refs/remotes/origin/parent; export STUB_BASE_REF
ANSWER=n human "$repo/main" run "$repo/wt" "$message"
unset STUB_BASE_REF
case $out in
  *'WARNING: this worktree was cut from parent, not main'*) pass "warns about a stacked worktree" ;;
  *) fail "warns about a stacked worktree" "$out" ;;
esac
case $out in
  *'leave origin/work in place'*) pass "says a remote branch stays" ;;
  *) fail "says a remote branch stays" "$out" ;;
esac

# Work that git status or add -A would get wrong
repo=$(new_repo hidden)
printf 'only copy\n' >"$repo/wt/untracked.txt"
git -C "$repo/wt" config status.showUntrackedFiles no
human "$repo/main" run "$repo/wt" "$message"
check "status.showUntrackedFiles=no can't hide work" "$(git -C "$repo/origin.git" show main:untracked.txt 2>&1)" "only copy"

repo=$(new_repo markers)
printf 'stashed\n' >"$repo/wt/file.txt"
git -C "$repo/wt" stash --quiet
commit_in "$repo/wt" file.txt other "first"
git -C "$repo/wt" stash pop --quiet >/dev/null 2>&1
human "$repo/main" run "$repo/wt" "$message"
refused "refuses unresolved conflicts without a merge" "unresolved conflicts"

repo=$(new_repo nested)
git init --quiet "$repo/wt/nested"
git -C "$repo/wt/nested" commit --quiet --allow-empty -m inner
human "$repo/main" run "$repo/wt" "$message"
refused "refuses an untracked nested repository" "nested git repository"

repo=$(new_repo skip)
git -C "$repo/wt" update-index --skip-worktree file.txt
human "$repo/main" run "$repo/wt" "$message"
refused "refuses skip-worktree files" "skip-worktree"

repo=$(new_repo inside)
printf 'x\n' >"$repo/wt/MSG.txt"
human "$repo/main" run "$repo/wt" "$repo/wt/MSG.txt"
refused "refuses a message file inside the worktree" "inside the worktree"

repo=$(new_repo locked)
git -C "$repo/main" worktree lock "$repo/wt"
human "$repo/main" run "$repo/wt" "$message"
refused "refuses a locked worktree" "is locked"

repo=$(new_repo submodule)
git -C "$repo/wt" -c protocol.file.allow=always submodule add --quiet "$repo/origin.git" sub >/dev/null 2>&1
human "$repo/main" run "$repo/wt" "$message"
refused "refuses initialised submodules" "submodules"

bare="$root/barelayout"
new_repo barelayout >/dev/null
git clone --quiet --bare "$bare/origin.git" "$bare/proj/.bare"
printf 'gitdir: ./.bare\n' >"$bare/proj/.git"
git -C "$bare/proj" worktree add --quiet -b barework "$bare/barewt"
git -C "$bare/barewt" remote add other "$bare/origin.git" 2>/dev/null
human "$bare/proj" run "$bare/barewt" "$message"
refused "refuses a bare repo with no main checkout" "no main checkout"

# Work written while the question waits is not pushed unseen
repo=$(new_repo late)
commit_in "$repo/wt" a.txt a "first"
origin_before=$(git -C "$repo/origin.git" rev-parse main)
STUB_DURING_PLAN="echo late >'$repo/wt/late.env'"; export STUB_DURING_PLAN
human "$repo/main" run "$repo/wt" "$message"
unset STUB_DURING_PLAN
refused "refuses when the worktree changed after the plan" "changed after the plan"
check "a changed worktree pushes nothing" "$(git -C "$repo/origin.git" rev-parse main)" "$origin_before"
check "a changed worktree keeps its commit" "$(git -C "$repo/wt" log -1 --format=%s)" "first"

# A branch with its own upstream is still deleted after the squash
repo=$(new_repo upstream)
commit_in "$repo/wt" a.txt a "first"
git -C "$repo/wt" push --quiet -u origin work
commit_in "$repo/wt" b.txt b "second"
human "$repo/main" run "$repo/wt" "$message"
check "finishes a branch with an upstream" "$code" 0
if git -C "$repo/main" show-ref --verify --quiet refs/heads/work; then fail "deletes a branch with an upstream" "still there"; else pass "deletes a branch with an upstream"; fi

# A tag named like a branch changes nothing
repo=$(new_repo tags)
commit_in "$repo/wt" a.txt a "first"
git -C "$repo/main" tag work
git -C "$repo/main" tag main
human "$repo/main" run "$repo/wt" "$message"
check "finishes with tags named like the branches" "$code" 0
check "lands past a tag named like the target" "$(git -C "$repo/origin.git" log -1 --format=%s refs/heads/main)" "Add the thing"
if git -C "$repo/main" show-ref --verify --quiet refs/heads/work; then fail "deletes a branch a tag shares its name with" "still there"; else pass "deletes a branch a tag shares its name with"; fi

# A stale local target doesn't put other people's commits in the plan
repo=$(new_repo stale)
git -C "$repo/main" fetch --quiet origin
advance_origin "$repo" other.txt x "SOMEONE ELSE"
git -C "$repo/main" fetch --quiet origin
git -C "$repo/wt" reset --quiet --hard origin/main
commit_in "$repo/wt" a.txt a "mine"
ANSWER=n human "$repo/main" run "$repo/wt" "$message"
case $out in
  *'SOMEONE ELSE'*) fail "the plan leaves out commits from a stale target" "$out" ;;
  *'mine'*) pass "the plan leaves out commits from a stale target" ;;
  *) fail "the plan leaves out commits from a stale target" "$out" ;;
esac
agent "$repo/wt" show
case $out in
  *'SOMEONE ELSE'*) fail "show leaves out commits from a stale target" "$out" ;;
  *) pass "show leaves out commits from a stale target" ;;
esac

# Work origin already has isn't reported as pushed
repo=$(new_repo already)
git -C "$repo/wt" -c user.name=t commit --quiet --allow-empty -m "same"
printf 'same\n' >"$repo/wt/s.txt"
git -C "$repo/wt" add -A
git -C "$repo/wt" commit --quiet --amend -m "same"
git -C "$repo/seed" pull --quiet --ff-only
printf 'same\n' >"$repo/seed/s.txt"
git -C "$repo/seed" add -A
git -C "$repo/seed" commit --quiet -m "same on origin"
git -C "$repo/seed" push --quiet origin main
human "$repo/main" run "$repo/wt" "$message"
check "work origin already has still finishes" "$code" 0
case $out in
  *'nothing to push'*) pass "says when there is nothing to push" ;;
  *) fail "says when there is nothing to push" "$out" ;;
esac

# A rebase that fails with no conflict says so
repo=$(new_repo prerebase)
commit_in "$repo/wt" a.txt a "first"
advance_origin "$repo" other.txt x "on origin"
hooks="$(git -C "$repo/main" rev-parse --absolute-git-dir)/hooks"
printf '#!/bin/bash\necho no rebases here >&2\nexit 1\n' >"$hooks/pre-rebase"
chmod +x "$hooks/pre-rebase"
human "$repo/main" run "$repo/wt" "$message"
check "a failed rebase stops with exit 1" "$code" 1
case $out in
  *'no rebases here'*'rebase onto main failed'*) pass "a failed rebase shows git's reason, not a conflict" ;;
  *) fail "a failed rebase shows git's reason, not a conflict" "$out" ;;
esac

# show
repo=$(new_repo show)
commit_in "$repo/wt" a.txt a "first"
agent "$repo/wt" show
case "$code:$out" in
  0:*"worktree: $repo/wt"*"branch: work"*"target: main"*"conflicts with origin/main: none"*"first"*) pass "show takes the current worktree" ;;
  *) fail "show takes the current worktree" "exit $code: $out" ;;
esac
agent "$repo/main" show
case "$code:$out" in
  0:*"worktree: $repo/wt"*) pass "show takes the only worktree from the main checkout" ;;
  *) fail "show takes the only worktree from the main checkout" "exit $code: $out" ;;
esac
git -C "$repo/main" worktree add --quiet -b team/other "$repo/wt2"
agent "$repo/main" show
refused "show refuses to guess between worktrees" "more than one worktree"
case $out in
  *"team/other"*) pass "show lists the branches to pick from" ;;
  *) fail "show lists the branches to pick from" "$out" ;;
esac
agent "$repo/main" show work
case "$code:$out" in 0:*"worktree: $repo/wt"*) pass "show finds a worktree by branch" ;; *) fail "show finds a worktree by branch" "$out" ;; esac
agent "$repo/main" show wt2
case "$code:$out" in 0:*"worktree: $repo/wt2"*) pass "show finds a worktree by directory" ;; *) fail "show finds a worktree by directory" "$out" ;; esac
agent "$repo/main" show other
case "$code:$out" in 0:*"worktree: $repo/wt2"*) pass "show finds a worktree by the end of its branch" ;; *) fail "show finds a worktree by the end of its branch" "$out" ;; esac
agent "$repo/main" show "$repo/wt2"
case "$code:$out" in 0:*"worktree: $repo/wt2"*) pass "show finds a worktree by path" ;; *) fail "show finds a worktree by path" "$out" ;; esac
agent "$repo/main" show nope
refused "show refuses an unknown name" "no worktree is named"
single=$(new_repo single)
git -C "$single/main" worktree remove "$single/wt"
agent "$single/main" show
refused "show refuses a repo with no worktree" "no linked worktree"
STUB_ACTIVE_WORKER="$repo/wt"; export STUB_ACTIVE_WORKER
agent "$repo/main" show work
refused "show refuses while a worker is active there" "still active"
unset STUB_ACTIVE_WORKER

# open
repo=$(new_repo open)
agent "$repo/main" open "$repo/wt" "$message"
check "open exits 0" "$code" 0
expected=$(printf 'bash %q run %q %q' "$(cd "$here/../scripts" && pwd -P)/finish-task.sh" "$repo/wt" "$message")
if grep -qx -- "path:$repo/main" "$STUB_LOG" && grep -qx 'create' "$STUB_LOG" && grep -qx -- '--focus' "$STUB_LOG" && grep -qxF -- "$expected" "$STUB_LOG"; then
  pass "open starts run in a new tab in the main checkout"
else
  fail "open starts run in a new tab in the main checkout" "$(cat "$STUB_LOG")"
fi
if grep -qx 'rm' "$STUB_LOG"; then fail "open removes nothing" "rm ran"; else pass "open removes nothing"; fi

STUB_ACTIVE_WORKER="$repo/wt"; export STUB_ACTIVE_WORKER
agent "$repo/main" open "$repo/wt" "$message"
refused "open refuses what run would refuse" "still active"
unset STUB_ACTIVE_WORKER

STUB_CREATE_FAIL=1; export STUB_CREATE_FAIL
agent "$repo/main" open "$repo/wt" "$message"
unset STUB_CREATE_FAIL
case "$code:$out" in
  1:*"not opened"*"run"*) pass "a failed open prints the command" ;;
  *) fail "a failed open prints the command" "exit $code: $out" ;;
esac

echo "$((count - failures))/$count passed"
[ "$failures" -eq 0 ]
