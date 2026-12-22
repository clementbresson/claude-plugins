---
name: self-review
description: Use when the user asks to review their own work before opening or merging a pull request and fix what is found, or to run review-and-fix rounds until the code is clean. Runs up to five blind rounds of peer-review's reviewers and verifiers on the working tree, fixes every confirmed issue after each round, and stops when a round confirms nothing new. When the rounds do not converge, it works out why and names what to improve in the codebase. Publishes the run as an artifact, with where the time went.
argument-hint: "[base branch]"
---

# Self-review

Review the work checked out here the way peer-review would review it as a pull request, fix
everything it confirms, and do it again, until a full round confirms nothing new. That is
**convergence**: the code as it stands has passed a complete independent review. The run
stops there, or after five rounds.

Code that keeps producing new issues round after round is telling something: a rule that
reads two ways, two patterns that each look right, a tangled module, intended behavior that
nobody wrote down. When the rounds do not converge, an analyst works out which, from the
run's history, and names what to change.

```
SCRIPT = python3 ${CLAUDE_SKILL_DIR}/scripts/self_review.py
PEER   = ${CLAUDE_SKILL_DIR}/../peer-review/reference
REF    = ${CLAUDE_SKILL_DIR}/reference
```

Each round runs peer-review's reviewers and verifiers, with their briefs and their bar
(`PEER/bar.md`), unchanged. A converged self-review means peer-review would find nothing either.

Needs Python 3 and git. The GitHub CLI is optional: with a pull request open for this branch,
its description and discussion give the reviewers the intent.

## The blind rule

Reviewers and verifiers never learn which round it is, that other rounds happened, or what
was fixed. A reviewer who knows the code was already reviewed expects less and finds less. A
verifier who knows it is the fourth round refutes more. Convergence would then measure those
expectations, not the code.

The script keeps the rounds alike: every round's workspace sits at the same path and is
rebuilt from nothing, and its worktree holds one commit with the code as it stands, so a fix
looks like any other line. Your part:

- The prompts below are the same, word for word, in every round. Add nothing: no round
  number, no "again", no "the remaining issues", no summary of earlier rounds.
- Write nothing into the workspace beyond what the steps say, and nothing about the run
  anywhere in the checkout: no code comment that mentions a review or a fix, no notes, no TODOs.
- Group and verify every round's candidates with the same care, whatever the round.

## Step 1 — Start

```bash
SCRIPT start [--base REF]
```

It reviews the branch checked out here, uncommitted changes and untracked files included,
against its base: the pull request's base, or the repo's default branch. A base the user names
goes to `--base`. It prints the run folder `RUN`.

Tell the user in one line: the branch, its base, the files, up to five rounds, and that
their working tree will be edited and nothing committed. They should not edit it during the run.

## Step 2 — Round

```bash
SCRIPT round RUN
```

It snapshots the working tree, prepares the round's workspace and prints `WS`, the round
number and the number of reviewers.

For each pair of a slice and a lens in `WS/context.json` (`slices`, `lenses`), start a
`general-purpose` subagent in the background with exactly this prompt, filled in:

> Read PEER/reviewer.md and follow it. Workspace: WS. Lens: LENS. Slice: SID. Write your
> findings to WS/findings/LENS-SID.json.

Keep at most 8 subagents running; start the next one each time one reports.

Done when every reviewer has replied.

## Step 3 — Group the candidates

```bash
SCRIPT candidates RUN
```

It gathers the findings into `WS/candidates.json` and prints one line per candidate. A
reviewer named under `no findings file from` gets one relaunch, then run `candidates` again.

Group the candidates that describe the same issue: the same root cause, even when found by
different lenses or placed on different lines. With no candidates at all, go to step 6.

## Step 4 — Verify

```bash
SCRIPT phase RUN verify
```

For each group, start a `general-purpose` subagent in the background, under the same limit:

> Read PEER/verifier.md and follow it. Workspace: WS. Candidates: C3, C8. Write your verdict
> to WS/verdicts/C3.json.

Name the file after the group's first id. With no confirmed verdict, go to step 6.

## Step 5 — Fix

```bash
SCRIPT phase RUN fix
```

Fix every confirmed issue, in the main checkout. Read its chain in the code first, then
make the change its `fix` describes, the codebase's existing way: the helper, rule or
pattern it names. Fix the cause, not the line the finding sits on.

- **Fix the code, never the standard.** Do not edit a rule file, disable a check, delete a
  test or add an exception comment to make a finding go away, unless the finding is about
  that file.
- **Leave git alone.** No commit, no stage, no stash. The user reviews the result.
- **Run only the checks** the repo's instructions or the user's ask for after a change.

Then write `WS/fixes.json`, one entry per confirmed verdict:

```json
[
  { "candidates": ["C3", "C8"], "status": "fixed", "note": "`createInvoice` now calls `getVatMultiplier(customer)`." },
  { "candidates": ["C5"], "status": "needs-decision", "note": "Fixing it changes the public `/orders` response: someone must choose between a new field and a version bump.", "sameAs": "R2-C4" }
]
```

- `fixed`: the code changed, and `note` says how.
- `needs-decision`: the fix changes something people rely on (a public contract, stored
  data, product behavior), and the code cannot tell which way is wanted. This is rare.
- `wrong`: reading the code, a link of the chain does not hold. `note` names the `path:line`
  that breaks it. This is rarer still: an independent verifier already confirmed the chain.
- `sameAs`: the ref (`R2-C4`) of an earlier round's finding that this one repeats, from
  `RUN/run.json`. Set it whenever the issue is the same, fixed or not.

Done when every confirmed verdict has an entry.

## Step 6 — Close the round

```bash
SCRIPT close RUN
```

It checks `fixes.json`, records the round, and prints the trend, one line per round: issues
raised, confirmed, fixed, left, and how many sit on lines an earlier fix wrote. Then it decides:

- `next`: go back to step 2.
- `converged`: the round confirmed nothing new, and the code did not change during it. Go to
  step 8.
- `stopped`: five rounds without converging. Go to step 7.

Only `close` decides. Do not stop early, and do not skip a round because the last one
looked clean. A round converges even with confirmed issues when each one is unfixed and
repeats one already left unfixed (`sameAs`). Any fix, or any new issue left unfixed, calls
for another blind round.

## Step 7 — Analyze (no convergence only)

Start one `general-purpose` subagent:

> Read REF/analyst.md and follow it. Run: RUN. Language: LANGUAGE. Write your analysis to
> RUN/analysis.json.

LANGUAGE is the one the user writes to you in.

## Step 8 — Write the report

```bash
SCRIPT phase RUN write
```

Write `RUN/report.json`, in the user's language:

```json
{ "summary": "What the branch does, in one sentence. How the run went: rounds, issues fixed, what is left. Where the code stands now." }
```

Then build the page:

```bash
SCRIPT build RUN
```

It writes `RUN/self-review.html`: the verdict, one bar per round, the analysis when there
is one, what is left for the user, every round's issues and what was done, and the time. It
rejects a report without a summary, or an analysis whose causes lack evidence; fix the file
and build again.

## Step 9 — Publish and clean up

Publish `RUN/self-review.html` as a private artifact with the artifact tool this session has
(the Artifact tool with `file_path`, or `publish_files` with the file served as `index.html`).
Use the page's title, the icon `code`, and a one-sentence description such as "Five review
rounds on feature-x: what each found and fixed, and why it did not converge." Without an
artifact tool, give the user the file's path.

```bash
SCRIPT cleanup RUN
```

It removes the review worktree, and prints the trend and where the time went: each round's
phases, when its reviewers and verifiers finished, and each phase's share of the whole.

## Step 10 — Hand over

Reply with the link and the verdict: converged in N rounds, or not.

- The trend in one line, such as `issues confirmed per round: 7 → 3 → 1 → 0`.
- What is left for the user: each issue not fixed, with its status and `file:line`.
- Without convergence: each cause in one line, with its improvement. Offer to file the
  codebase improvements in the repo's backlog, with the backlog skill when it is available.
- The time lines `cleanup` printed, unchanged, in a code block.

End with: the fixes are in the working tree, uncommitted. Review them with `git diff`.
