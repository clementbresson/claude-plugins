---
name: peer-review
description: Use when the user asks to review a pull request or a branch for issues, such as a colleague's PR or a review pass before merging. Independent agents look for broken behavior, security and performance problems, and departures from the codebase's rules and patterns. Others then try to refute each finding, and only verified issues are published as an artifact, each with a short comment ready to post on the PR.
argument-hint: "[PR number, PR URL or branch]"
---

# Peer review

Find the issues a senior reviewer would raise on a pull request, and only those: broken
behavior, security, performance, and code that departs from the codebase's written rules or
established patterns. Every finding must clear **the bar** in `reference/bar.md`: introduced
by the PR, real, with a trigger that will happen, and serious enough to fix before merging.

Three kinds of agents, so that no finding rests on one opinion:

- **Reviewers** work alone through one **lens**, on one **slice** of the changed files
  (about 1,500 changed lines), and write their candidate findings to disk.
- **Verifiers** each take one candidate and try to refute it against the code.
- **You** orchestrate, then turn the confirmed findings into a page. Each finding explains
  its chain, the facts that lead from the change to the consequence, and carries a comment
  ready to post.

```
SCRIPT = python3 ${CLAUDE_SKILL_DIR}/scripts/review.py
REF    = ${CLAUDE_SKILL_DIR}/reference
```

Needs Python 3 and git, and for a pull request the GitHub CLI, logged in (`gh auth status`).

## Step 1 — Prepare

```bash
SCRIPT prepare TARGET
```

TARGET is the PR number, PR URL or branch named in the request. Without one, the script takes
the current branch's PR, or the branch itself when it has none (`--base REF` sets its base).

The script fetches the PR without touching the user's checkout, puts the code at the PR head
in a worktree under the workspace, cuts the changed files into slices, and lists the repo's
rule files. It prints the workspace path `WS` and the number of reviewers. Tell the user in one
line what will run: the PR, its slices, the reviewer count.

Done when it prints `workspace`.

## Step 2 — Review

For each pair of a slice and a lens, both listed in `WS/context.json` (`slices`, `lenses`),
start a `general-purpose` subagent in the background with exactly this prompt, filled in:

> Read REF/reviewer.md and follow it. Workspace: WS. Lens: LENS. Slice: SID. Write your
> findings to WS/findings/LENS-SID.json.

The prompt stays this bare: no summary of the PR, no hint of what you suspect. Reviewers who
start from the code alone are independent of you and of each other. Keep at most 8 subagents
running; start the next one each time one reports.

Done when every reviewer has replied.

## Step 3 — Group the candidates

```bash
SCRIPT candidates WS
```

It gathers every findings file into `WS/candidates.json`, gives each candidate an id (`C1`,
`C2`…), and prints one line per candidate. A reviewer named under `no findings file from` gets
one relaunch, then run `candidates` again; ids already given stay the same.

Group the candidates that describe the same issue: the same root cause, even when found by
different lenses or placed on different lines. Most groups hold a single candidate.

Done when every candidate is in exactly one group. With no candidates at all, go to step 5.

## Step 4 — Verify

```bash
SCRIPT phase WS verify
```

For each group, start a `general-purpose` subagent in the background, under the same limit:

> Read REF/verifier.md and follow it. Workspace: WS. Candidates: C3, C8. Write your verdict
> to WS/verdicts/C3.json.

Name the file after the group's first id. The verifier gets the candidates and the code, never
your opinion of them.

Done when every group has a verdict file.

## Step 5 — Write the review

```bash
SCRIPT phase WS write
```

Write `WS/review.json`. Each confirmed verdict becomes a finding:

```json
{
  "summary": "What the PR does, in one or two sentences, then the verdict.",
  "findings": [
    {
      "candidates": ["C3", "C8"],
      "kind": "broken",
      "severity": "blocker",
      "title": "Invoices of customers created before VAT support total 0",
      "file": "src/billing/invoice.ts",
      "line": 42,
      "endLine": 43,
      "side": "new",
      "chain": ["…", "…", "…"],
      "trigger": "…",
      "impact": "…",
      "fix": "…",
      "checked": ["…"],
      "comment": "…",
      "alreadyRaised": { "by": "login", "url": "https://…" }
    }
  ],
  "dropped": [ { "candidates": ["C5"], "reason": "…" } ]
}
```

Start from the verifier's corrected fields, and read the code of each finding yourself: the
hunk and every link of the chain. Writing is the last check. A finding whose chain does not
hold as you write it goes to `dropped`, with the reason. An issue you notice yourself takes the
reviewers' road: write it to `WS/findings/lead-SID.json` in their format, run `candidates`, and
verify it. `alreadyRaised` is set when `WS/existing-comments.json` shows someone already made
the same point on the PR, so the user does not post it twice.

**Languages.** Everything but the comment is written in the language the user writes to you
in. The comment is written in the review language: the one the user names, in this request or
in their standing instructions (CLAUDE.md, memory). Without one, use the language of the PR
discussion in `existing-comments.json`, and failing that, the language of the PR description.

**Teach the chain.** The page is read by someone who has not read the PR. Each step of `chain`
is one fact in one sentence, ending with its `path:line` in backticks. The steps go in order,
from the change to the consequence, so that the reader reaches the issue on their own. The
`title` names the consequence ("Invoices of old customers total 0"), not the code construct.
`trigger` names the real case, `impact` what a person or system sees, and `fix` what to change,
naming the existing helper or rule to use when there is one.

**The comment** is what the user will post on the PR, as themselves, to a colleague. It has one
to three sentences: what goes wrong and when, then the fix, or a question that leads to it.
Code goes in backticks. A rule comment names the rule's file, and a pattern comment names
where the existing way lives. It is plain, direct and ready to paste.

Only `code` and `**bold**` markup is rendered.

Done when every confirmed candidate sits in exactly one finding or in `dropped`.

## Step 6 — Build

```bash
SCRIPT build WS
```

It writes `WS/review.html` from a fixed template: findings ordered blockers first, each with
its code excerpt from git and, for a PR, a link to its line on GitHub. It rejects the review
when a candidate lacks a verdict, when a finding was not confirmed, when a confirmed candidate
is missing, when a line sits outside the diff, when a field is empty, or when a comment runs
long. It lists every problem at once; fix `review.json` and build again.

Done when it prints `Wrote`.

## Step 7 — Publish and clean up

Publish `WS/review.html` as a private artifact with the artifact tool this session has (the
Artifact tool with `file_path`, or `publish_files` with the file served as `index.html`). Use
the page's title, the icon `code`, and a one-sentence description such as "Verified issues in
pull request #123, each with a comment ready to post." Without an artifact tool, give the
user the file's path instead.

Then remove the worktree:

```bash
SCRIPT cleanup WS
```

It also prints where the time went: each phase, its share, and when the reviewers and
verifiers finished. The workspace keeps its JSON files, the page and `timings.json`, so
follow-up questions can be answered from them. The next review of the same target replaces it.

## Step 8 — Hand over

Reply with the link and the verdict, then one line per finding: severity, title, `file:line`.
Then the funnel: how many reviewers, candidates raised, confirmed, and reported. End with the
time lines `cleanup` printed, unchanged, in a code block. The user posts the comments they
choose: everything here stays local.
