# claude-plugins

Claude Code skills I use across projects, shipped as one plugin, `clementbresson`,
so every skill is called as `/clementbresson:<skill>`.

| Skill | What it does |
|---|---|
| [`/clementbresson:pr-review`](#pr-review) | Turns a pull request into a logical reading order |
| [`/clementbresson:peer-review`](#peer-review) | Reviews a pull request: only verified issues, each with a comment ready to post |
| [`/clementbresson:self-review`](#self-review) | Reviews and fixes your own branch, round after round, until a blind review finds nothing new |
| [`/clementbresson:branch-tour`](#branch-tour) | Teaches a finished branch top-down: big picture, map, then every diff |
| [`/clementbresson:demo-video`](#demo-video) | Records a captioned demo video of a local web app |
| [`/clementbresson:ddd-map`](#ddd-map) | Maps a codebase's domain (DDD) as an interactive page |
| [`/clementbresson:backlog`](#backlog) | Keeps a repo-local backlog in `docs/todos/` |
| [`/clementbresson:orca-new-task`](#orca-new-task) | Starts a task: a supervised Orca worker does it and reports back |
| [`/clementbresson:orca-finish-task`](#orca-finish-task) | Finishes a task: squash, land, push, update local, delete the worktree, clean up |

## Install

No clone needed — Claude Code fetches the marketplace straight from GitHub.

```bash
claude plugin marketplace add clementbresson/claude-plugins
claude plugin install clementbresson@clementbresson
```

Or from inside a Claude Code session:

```
/plugin marketplace add clementbresson/claude-plugins
/plugin install clementbresson@clementbresson
```

Restart Claude Code afterwards so the skills load.

### Update

```bash
claude plugin marketplace update clementbresson
claude plugin update clementbresson@clementbresson
```

### Uninstall

```bash
claude plugin uninstall clementbresson@clementbresson
claude plugin marketplace remove clementbresson
```

---

## pr-review

GitHub lists a PR's changed files alphabetically, which has nothing to do with
how the change should be read. `pr-review` fixes that from inside GitHub itself:

1. **Hides the noise.** Lockfiles, generated output, snapshots, vendored code and
   pure renames are marked as *Viewed*, so GitHub collapses them natively.
2. **Orders the rest by dependency.** The order comes from the import graph
   (topological sort), so the same PR always gets the same order.
3. **Groups and explains.** Related files are grouped, each group with a short
   explanation of what changed.
4. **Writes a walkthrough into the PR description**, with a checkbox and a deep
   link per file.

It maps the PR; it does not review the code.

### Requirements

- [GitHub CLI](https://cli.github.com) installed and logged in (`gh auth status`)
- Write access to the PR (to edit its description)

### Usage

Open Claude Code in the repo and ask in plain words:

```
give me a reading order for PR 123
this PR is too big, walk me through it
```

Or call the skill directly. With no number it uses the PR of the current branch:

```
/clementbresson:pr-review 123
```

### What it changes on GitHub

- **PR description:** only the block between `<!-- pr-flow:start -->` and
  `<!-- pr-flow:end -->` is written. The rest of the description is left
  untouched, and re-running replaces just that block.
- **Viewed state:** noise files are ticked as *Viewed* for you only (viewed
  state is per-user). Every marked file is listed in the walkthrough and in
  Claude's reply. Untick any of them on the *Files changed* tab to bring it back.

---

## peer-review

Ask « review PR 123 ». It finds the issues a senior reviewer would raise on a pull
request, and only those:

1. **Independent reviewers.** The changed files are cut into slices of about 1,500
   lines. Each slice gets four reviewer agents, each working alone through one lens:
   behavior change by change, behavior and performance along each real flow (with the
   data production holds), security, and the codebase's conventions (its written rules
   and its established patterns, including code that rebuilds what already exists or
   brings a new pattern no human asked for). Reviewers get the code and nothing else,
   so they don't share a bias.
2. **Every finding is challenged.** One verifier agent per candidate rebuilds its
   reasoning from the code and looks for what would refute it: a guard upstream, a
   global middleware, an index, a rule out of scope, a team already moving to the new
   way. What it cannot confirm is dropped.
3. **A high bar.** An issue is reported only when the PR introduced it, it is real,
   it has a trigger that will happen with real users and data, and it must or should
   be fixed before merging. No nits, no style, no improbable paths, nothing the
   linter or test suite will catch.
4. **A page to work from.** The verified issues are published as a private claude.ai
   artifact. Each one has the code, the reasoning step by step, when it happens, the
   impact, the fix, what the verifier checked, and a short comment for its line, with a
   copy button, a link to that line on GitHub and a *Posted* checkbox.

Comments are written in the language you ask for, in the request or in your
`CLAUDE.md`; otherwise in the language of the PR's discussion. The rest of the page is
in the language you write in. Nothing is posted to GitHub: you post the comments you
choose.

At the end you also get where the time went: each phase (prepare, review, group, verify,
write, build, publish) with its share, and when the reviewers and verifiers finished,
including the slowest one.

The PR is checked out in a separate worktree under a locally ignored `.peer-review/`
folder, so your checkout is never touched. Line positions, code excerpts and links
come from git, and the build refuses a finding no verifier confirmed, a confirmed
issue left out, or a comment on a line outside the diff.

### Requirements

- Python 3 and git
- [GitHub CLI](https://cli.github.com) logged in, to review a pull request (a local
  branch works without it, with no GitHub links)
- Claude Code with artifacts enabled (claude.ai login), to publish the page

### Usage

```
/clementbresson:peer-review 123
/clementbresson:peer-review https://github.com/acme/shop/pull/123
/clementbresson:peer-review                # the current branch's PR
```

To always get the comments in one language, add a line to your `~/.claude/CLAUDE.md`
such as « Write pull request review comments in French. »

---

## self-review

Ask « self-review my branch » before opening a pull request. It reviews your work the
way [peer-review](#peer-review) would, fixes everything it confirms, and does it again,
until a full review finds nothing new:

1. **Rounds.** Each round runs peer-review's reviewers and verifiers, with the same
   lenses and the same bar, on your working tree, uncommitted changes included. Then it
   fixes every confirmed issue in your checkout, the codebase's existing way. Up to five
   rounds.
2. **Blind reviewers.** No reviewer or verifier learns which round it is, or what was
   fixed. Every round's workspace has the same path and is rebuilt from nothing, and it
   holds a single commit with the code as it stands, so a fix looks like any other line.
   Knowing the code was already reviewed would make them find less, and the run would
   seem to converge when the code had not.
3. **Convergence.** The run stops when a round confirms nothing new and changes no code.
   Each round's findings are checked with `git blame` against the earlier rounds' fixes,
   so you see which issues the fixes themselves caused.
4. **When it does not converge.** Code that keeps producing new issues is a smell. An
   analyst agent reads the run's history and names the causes: a rule that reads two
   ways, two patterns that each look right, a tangled module, intended behavior nobody
   wrote down, fixes that missed. Each cause comes with its evidence and what to change
   in the codebase.
5. **A page and the time.** The run is published as a private claude.ai artifact: one
   bar per round, what is left for you to decide, each round's issues and fixes, the
   analysis, and where the time went, by round and by phase.

Nothing is committed: you review the fixes with `git diff`. Don't edit the checkout
while it runs. A round costs as much as a peer-review, so a five-round run costs up to
five times that.

### Requirements

- Python 3 and git
- peer-review, which ships in the same plugin
- [GitHub CLI](https://cli.github.com), optional: with a pull request open for the
  branch, its description and discussion give the reviewers the intent
- Claude Code with artifacts enabled (claude.ai login), to publish the page

### Usage

```
/clementbresson:self-review               # against the PR's base, or the default branch
/clementbresson:self-review develop       # against another base
```

---

## branch-tour

Call it when the work on a branch is done. It builds a private claude.ai
artifact that teaches **every** change on the branch to someone who has never
opened the repo, top-down, over three levels:

1. **The big picture.** What the branch adds, why it was needed, what changes
   for users, API clients, developers or operations once it is merged, the
   words to know, how it works (with sequence, flow, state, class or ER
   diagrams where a picture helps), and why it is built this way.
2. **Where it lives.** A map of the parts of the codebase the branch touches
   and the parts around them, coloured new, changed, unchanged or outside the
   repo from git. Each part says what it is, what uses it, and which steps
   change it. Click a part on the map to drill in, or show only its steps.
3. **Step by step.** Files grouped into steps in reading order, foundations
   first, then side changes, then chores such as lockfiles. Each step says
   what that part of the code is before saying what changes; each file says
   what it is and who uses it, above its full diff with a *Seen* checkbox.
   Seen files collapse, a progress bar tracks the rest, and `j` / `k` / `s`
   move through the tour from the keyboard. As on GitHub, *Hide whitespace*
   drops indentation-only changes, and the arrows between hunks show the
   unchanged lines around them.

The page is always the same template. The diff comes straight from git (merge
base to working tree, so uncommitted and untracked files are included), and
the build refuses a tour that leaves out or repeats a changed file, or leaves a
file of the story off the map. Claude only writes the explanations, the map
and the order.

Re-running on the same branch updates the same artifact. Seen marks carry over
for files whose diff has not changed since.

### Requirements

- Python 3 and git
- Claude Code with artifacts enabled (claude.ai login)

### Usage

```
/clementbresson:branch-tour            # compare with origin/HEAD, main or master
/clementbresson:branch-tour develop    # compare with another base branch
```

---

## demo-video

Ask for « a demo video of feature X ». Claude plans the story with you, writes
a scenario (plain JavaScript, one section per part of the story), and records
it in a headless Chrome on your local instance:

1. **Captions and a cursor.** Each step gets a numbered caption held long
   enough to read, and a visible cursor shows every click. Both survive page
   loads, even across origins.
2. **Fast-forwarded waits.** AI answers and page loads are squeezed to 1.5 s
   or less under a « ⏩ » badge; the rest plays at a quick human pace.
3. **No encoder to install.** Chrome records the video itself (WebM). When
   `ffmpeg` works, it writes an MP4 with chapters instead.
4. **Checked before and after.** A dry run must pass before the real take.
   Afterwards, one sample frame per section is checked and a chapter list
   is written next to the video.

### Requirements

- Google Chrome, Node 20+
- Playwright in the project, or `npm install --prefix ~/.cache/demo-video playwright-core`
  (no browser download: the system Chrome is used)

### Usage

```
/clementbresson:demo-video invoice reminders
```

---

## ddd-map

Ask for « a DDD analysis of this codebase ». Claude reads the domain out of
the code and publishes it as a private claude.ai page you browse top-down:

1. **The business domain**, from the docs, the code and the product's public
   website.
2. **Subdomains**, classified core, supporting or generic, each with the
   evidence for its type.
3. **The context map**: bounded contexts, the subdomains they implement, the
   external systems, and how they depend on each other (upstream and
   downstream, ACL, OHS, shared kernel…), each relationship with the code
   that proves it.
4. **Inside each context**: its ubiquitous language, aggregates with their
   invariants, entities and value objects with attributes and behaviour, use
   cases (commands and queries), domain events, services and findings. Every
   item links to its code.

A glossary puts side by side the terms that mean different things in
different contexts, and a search box finds any concept.

**Only where there is DDD to read.** The scan first measures how much of the
code uses DDD's own vocabulary (aggregate roots, value objects, domain
events, domain folders). On a codebase with none, it stops and says so
instead of inventing a model; ask again to map it anyway.

**Large codebases.** It is built for several hundred thousand lines. A
script inventories the code (size, churn, owners, schema, import graph,
vocabulary) and cuts it into slices of about 15k lines; one subagent
explores each slice and writes notes to disk; Claude merges the notes into
the strategic design; one subagent per context writes its tactical model and
checks it against the code. The script refuses a model that leaves source
files outside every context or cites code that does not exist. Everything is
kept in a locally ignored `.ddd-map/` folder in the main checkout, so an
interrupted run resumes, and a re-run re-explores only the slices whose code
changed.

### Requirements

- Python 3 and git
- Claude Code with artifacts enabled (claude.ai login)

### Usage

```
/clementbresson:ddd-map                  # the whole repository
/clementbresson:ddd-map apps/api         # one part of it
```

---

## backlog

Sets up a backlog that lives in the repo, as plain markdown in `docs/todos/`:

1. **An index.** `TODO.md` lists every open ticket on one line, under CRITICAL,
   HIGH, MODERATE or LOW, most urgent first. It is the only place that holds a
   ticket's priority.
2. **One file per ticket.** Problem, fix, and conditions anyone can check. Closing
   a ticket deletes its file and its line, once those conditions are shown true.
3. **Blocks.** All the tickets of one big thing carry the same tag, and the block
   has one goal: the end state that says it is finished. Tickets keep their own
   priorities, so `backlog.sh blocks` prints each block with its tickets.
4. **References in no order.** `T-K7M2` instead of `T-025`, so parallel branches
   can file tickets without clashing, and an id says nothing about age or priority.

**Work outside the code, in the same backlog.** A vendor dashboard, a production
check or a decision is a ticket tagged `human`, in the same block as the code it
belongs to, so a feature reads as one list and either side can wait on the other.
Every ticket also has a `when`: `now`, `from` or `by` a date, or `after` or `before`
a condition. `backlog.sh human` prints what a person can do today, what depends on a
condition, and what is still waiting.

**Slice it any way.** Tickets carry free tags in their frontmatter, and `backlog.sh
list` combines priority, type, block and tags: `list debt critical`, or `list
feature-x human` for what a person still owes on that feature.

**Always the same format.** `backlog.sh new` creates each ticket from
`TEMPLATE.md`, with its type and date in frontmatter, and `backlog.sh check` rejects
a ticket or index line that strays from the format or keeps template text. Nothing
forces `check` to run unless a team adds it to CI.

**Agents use it on their own.** An agent that finds an issue it won't fix in the
current change files a ticket. In a repo with no backlog it creates nothing and
mentions the finding instead. The rules (`TODO_RULES.md`), the template, the script
and a pointer in `CLAUDE.md` or `AGENTS.md` all live in the repo, so collaborators
without the plugin get the same behaviour.

A repo with an older `docs/todos/` keeps its tickets and numeric ids when migrated.

### Requirements

- `sh`, git and the usual `grep`, `sed` and `awk`

### Usage

```
/clementbresson:backlog set up
/clementbresson:backlog add a todo: the login page flashes
/clementbresson:backlog what's next
/clementbresson:backlog what's on me
/clementbresson:backlog what's critical in the technical debt
/clementbresson:backlog close T-K7M2
```

---

## orca-new-task

Starts a new task. The agent in a repo's main checkout stays the orchestrator: it
investigates, plans, reviews and relays, and never does the work itself.

1. **A brief that stands alone.** Goal, done criteria, findings with `file:line`,
   decisions, constraints, verification and what not to do, written to a file.
2. **Your confirmation, every time.** One question per task, with the exact brief
   in the preview. An approval covers that one start.
3. **A worker in its own worktree.** A supervised Orca worker, always from the
   freshly fetched default branch and never from a linked worktree. The new
   worktree is revealed in the Orca app, as if you had created it there.
4. **Reports while you keep talking.** The orchestrator waits in the background,
   answers the worker's questions, checks its report and relays the outcome with
   its evidence. You land the work, for example with
   [`orca-finish-task`](#orca-finish-task).

### Requirements

- [Orca](https://github.com/stablyai/orca) running, with its `orca` CLI on `PATH`.
  The skill refuses to start outside an Orca terminal or in a repo Orca doesn't manage
- `bash`, git, and a repo whose `origin/HEAD` is set

### Usage

```
/clementbresson:orca-new-task fix the flaky login test
/clementbresson:orca-new-task in ../other-repo, bump the shared schema
```

Tests, using a stub `orca` and temporary git repos:

```bash
bash plugins/clementbresson/skills/orca-new-task/tests/start-task.test.sh
```

---

## orca-finish-task

Finishes an Orca worktree in one step, when you decide the work is ready.

1. **Conflicts, a commit message and a plan.** You run the command, from the
   orchestrator or from the worktree's own session. The agent first checks the work
   against the target, and resolves any merge conflicts in the worktree, asking you about
   any that aren't trivial. Then it writes the commit message and opens a tab in the main
   checkout, showing the commits, loose work, full message and everything that will
   happen.
2. **Your `y`.** Nothing changes before you answer in that tab.
3. **Squash and land.** Everything in the worktree, committed or not, becomes one
   commit on top of the branch the main checkout has out. History stays linear. It is
   pushed to `origin`, then the local branch is updated, so local never lags behind.
4. **Clean.** Orca runs the repo's archive hook, then closes the worktree's terminals
   and deletes the worktree and its branch.

Only you can land. The skill can't be started by a model, and the script refuses a
Claude Code session or a caller without a terminal, and never runs without your
answer. These stop an agent by accident or by misjudgment, not one set on bypassing them.

Every stop says what stands, and running the same command again picks up from there:

| Stop | What stands |
|---|---|
| A commit hook fails | Nothing landed. The commits are restored and all the work is staged |
| A conflict, when the target moved after the check | Nothing landed. The work is one commit on the branch, ready for `git merge` |
| The push is rejected | Nothing landed, and local is untouched |
| The archive hook fails | The work has landed. The worktree is kept until the hook passes or you waive it |

It refuses before changing anything when the main checkout has uncommitted changes,
when local and `origin` have diverged, while a supervised worker is still active in the
worktree, or from a terminal inside the worktree. It also refuses work it can't land
safely: conflicts with the target, unresolved conflicts, a nested git repo, skip-worktree files, a locked worktree or
initialised submodules. If the worktree changes after the plan is shown, it stops and asks
for a new run. It never force-pushes. A branch already pushed to `origin` stays there, and
the plan gives the command to delete it.

### Repo cleanup

This is Orca's own archive hook, in `orca.yaml` at the repo root, so stopping
containers, wiping databases and the like live in the repo:

```yaml
scripts:
  archive: ./scripts/my-cleanup "$ORCA_WORKTREE_PATH"
```

It runs under `bash` in the worktree, before anything is deleted, with
`ORCA_WORKTREE_PATH`, `ORCA_ROOT_PATH` (the main checkout) and `ORCA_WORKSPACE_NAME` set.
It has a 2-minute limit, and a failure blocks the removal, so it must succeed when there
is nothing to clean.

### Requirements

- [Orca](https://github.com/stablyai/orca) running, with its `orca` CLI on `PATH`, and a
  worktree Orca manages
- `bash`, git (2.40 or later to catch conflicts before the plan), and an `origin` that
  accepts direct pushes to the target. For a repo
  that lands through pull requests, use its own flow

### Usage

```
/clementbresson:orca-finish-task
/clementbresson:orca-finish-task fix-flaky-login
```

Tests, using a stub `orca`, temporary git repos and a real pseudo-terminal, which need `python3`:

```bash
bash plugins/clementbresson/skills/orca-finish-task/tests/finish-task.test.sh
```

---

## Local development

```bash
claude plugin validate ./plugins/clementbresson
claude plugin validate .
claude plugin marketplace add ./
claude plugin install clementbresson@clementbresson
```

A new skill goes in `plugins/clementbresson/skills/<name>/SKILL.md` and is
called as `/clementbresson:<name>`.

Bump `version` in `plugins/clementbresson/.claude-plugin/plugin.json` on each
release — installed copies only update when it changes.

## License

MIT
