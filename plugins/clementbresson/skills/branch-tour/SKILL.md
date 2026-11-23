---
name: branch-tour
description: Walk through everything a finished branch changed, top-down, as an interactive artifact page: the big picture and the why, a clickable map of where the change lives, then every file in reading order with a seen checkbox.
disable-model-invocation: true
argument-hint: "[base branch]"
---

# Branch tour

Build a page that teaches a branch to a **newcomer**: a developer who reads code well but
has never opened this repo. The page goes **top-down** over three levels, and each level
answers the questions the next one raises:

1. **The big picture**: what the branch adds, why it was needed, what changes for whom once
   it is merged, the words to know, how it works, and why it is built this way.
2. **Where it lives**: a map of the parts of the codebase the branch touches and the parts
   around them, with what each part is and who uses it. Clicking a part leads to the steps
   that change it.
3. **Step by step**: every changed file, grouped into steps in reading order. A step first
   says what that part of the code is, then what changes in it. A file says what it is and
   who uses it, above its full diff and a *Seen* checkbox.

The page is always the same template. The diff on it comes straight from git through
`scripts/tour.py`. You write one thing: the tour JSON, which explains, maps, orders and
groups.

`$ARGUMENTS` is an optional base branch. Without it the script uses `origin/HEAD`, then
`main`, then `master`.

## Step 1 — Collect

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/tour.py files --base BASE   # omit --base when no argument
```

It prints the branch, the merge base, `previous tour URL` when this branch already has a
page, and one line per changed file: status, `+`/`-` counts, path, and tags such as
`lockfile`, `generated`, `binary`, `untracked`. The comparison runs from the merge base to
the working tree, so uncommitted and untracked files are part of it.

Done when you have the file list and the merge base hash.

## Step 2 — Read every change

Read the full diff: `git diff MERGE_BASE`, and the contents of each untracked file. On a
large branch read it a few files at a time with `git diff MERGE_BASE -- PATH`.

Files tagged `lockfile` or `generated` need only their stats. Every other file is read,
because a group can only be explained by someone who has seen what is in it.

Done when every untagged file's diff has been read.

## Step 3 — Learn the frame

The newcomer needs what the diff leaves out: what the changed code is for, who calls it, and
why the change was made. Find it now, read-only.

- **Parts.** For each folder or module the branch touches, find what it is: its README or
  docs, its entry point, what it exports. Note the parts around it that the change relies on
  or that rely on it, unchanged ones included. They go on the map as context.
- **Files.** For each changed file that already existed, read enough of the whole file, not
  only its hunks, to say in one line what it does.
- **Callers.** For each changed function, type, route, setting or command, search its uses
  (`git grep`) to say who uses it. Follow the callers up to what a person reaches: a page, an
  endpoint, a command, a job. That is where the visible changes show.
- **The why.** Read the commit messages, the pull request if one exists (`gh pr view --json
  title,body` when `gh` is installed), any docs or decision records on the branch, and what
  this conversation says. When nothing records the reason for a choice, write that the
  reason is not recorded.

Done when, for every step you plan, you can say what that part of the code is, who uses it,
what changes, and why it is done this way.

## Step 4 — Write the tour

Write the tour JSON in the session scratchpad, at `branch-tour/<branch>.json` with `/` in the
branch name replaced by `-`.

```json
{
  "version": 2,
  "title": "Invoice reminder emails",
  "summary": "The whole branch in 2 to 4 sentences.",
  "why": "The problem or need before this branch.",
  "visible": [
    { "who": "user", "change": "Customers get an email 3 days before an invoice is due.", "steps": [2, 3] }
  ],
  "glossary": [
    { "term": "Dunning", "meaning": "Reminding a customer about an unpaid invoice.", "path": "src/billing/dunning.ts" }
  ],
  "how": "The mechanism end to end, following one concrete case.",
  "diagrams": [
    { "title": "Sending one reminder", "mermaid": "sequenceDiagram\n  Cron->>Billing: run reminders", "caption": "Optional." }
  ],
  "decisions": [
    { "choice": "Reminders are computed from the due date.", "why": "…", "instead": "a fixed daily batch" }
  ],
  "map": {
    "areas": [
      {
        "name": "API server",
        "about": "What this region of the codebase is.",
        "parts": [
          { "id": "billing", "name": "Billing", "about": "What it is and does today.", "paths": ["src/billing/"] },
          { "id": "email", "name": "Email provider", "about": "Third-party service that sends mail." }
        ]
      }
    ],
    "links": [ { "from": "billing", "to": "email", "label": "sends reminders through" } ]
  },
  "groups": [
    {
      "title": "The reminder schedule as a domain type",
      "role": "main",
      "context": "What this part of the code is and does before the change, and who relies on it.",
      "description": "What this step changes, why, and how it connects to the previous step.",
      "files": [
        {
          "path": "src/billing/send-reminders.ts",
          "about": "The job that finds overdue invoices and emails their owners.",
          "usedBy": ["src/jobs/daily.ts", "the nightly scheduler"],
          "note": "What changes in this file, when the description does not already say it.",
          "focus": [
            { "start": 40, "end": 62, "side": "new", "note": "Why the retry window starts at the due date." }
          ]
        }
      ]
    }
  ]
}
```

### Level 1: the big picture

- **`title`** names the branch's work in two to four words. It becomes the artifact's name.
- **`summary`** gives the whole branch in two to four sentences.
- **`why`** says what was missing or wrong before this branch, and for whom.
- **`visible`** lists what changes for whom once the branch is merged. `who` is `user`
  (product behaviour and screens), `api` (clients of an API or library), `developer`
  (commands, conventions, how to work in the repo) or `ops` (deploys, settings, environment
  variables, migrations, jobs). `steps` lists the step numbers that make the change. For a
  refactor, say what stays the same for users and what changes for developers.
- **`glossary`** defines, in one clause each, every project word the newcomer meets in the
  tour: domain terms, internal type names, tools. `path` names the file that defines it.
- **`how`** explains the mechanism end to end by following one concrete case through it.
- **`decisions`** holds the choices a reviewer would question: the `choice`, `why`, and
  `instead`, the real alternative it beat.

### Level 2: the map

`map.areas` are the big regions of the codebase: an app, a package, a layer. Each holds
`parts`, the units the newcomer will hear named: a module, a service, a feature folder.

- **`id`** is lowercase letters, digits and hyphens.
- **`about`** says what the part is and does today, whatever the branch changes.
- **`paths`** are the folders (ending in `/`) and files it owns, relative to the repo root
  and known to git. A part with no paths is outside the repo: a third-party API, the
  browser, a queue.

`map.links` say who uses whom, with a short `label`. The page colours each part from git:
new, changed, unchanged context, or outside the repo.

Every changed file of a main or side step sits inside some part. Add the unchanged parts the
newcomer needs to place the change: what calls it, what it calls, where a request starts.
Keep to the region that matters for this branch, usually 3 to 12 parts.

### Level 3: the steps

**Order: foundations first.** Lead with what the rest is built on, then follow the flow of
the change: types and schema, then domain logic, then use cases, then wiring (API, jobs, DI),
then UI. A test goes in the group of the code it tests, right after that code. Inside a group,
a file comes after the files it depends on. Changes unrelated to the main story come after it
as their own groups, with `"role": "side"`. Lockfiles, generated output, config bumps and
formatting-only files close the tour in `"role": "chore"` groups. Everything else is
`"role": "main"` (the default).

**Group by intent.** A group is one step of the story: a set of files that only make sense
together. Split a step that carries two ideas, and merge steps too thin to explain alone.

- **`context`** says what this part of the code is and does before the change, and who relies
  on it. Main and side steps need it.
- **`description`** says what the step changes, why, and how it links to the step before.
- **`diagrams`** is optional, for a step whose logic a picture explains.

Each file:

- **`about`** says in one line what the file is for. Files of main and side steps need it.
- **`usedBy`** lists who uses the file. A changed file's path becomes a link to its diff;
  anything else shows as written.
- **`note`** says what changes in this file, when the step's description leaves it out. When
  most of a file's diff is re-indentation, say so: the page's **Hide whitespace** toggle shows
  only the real change.
- **`focus`** marks a hard region inside a diff with a margin note: a tricky algorithm, a
  subtle ordering, a non-obvious edge case. `start` and `end` are line numbers on the `side`
  of the diff, `new` for added or kept lines, `old` for deleted ones, and must fall inside a
  hunk. Most files need no focus.

### Writing for the newcomer

- Explain the frame before the change: the part, then the file, then the diff.
- Give every project word its meaning the first time it appears, inline or in the glossary.
- Name a thing by what it means for the product first, then by its code name in backticks.
- Follow one concrete example rather than describing the general case.
- Describe what the code does and why. The page is a walkthrough, not a review.
- Size the tour to the branch: a three-file fix gets short sections and a small map.
- Separate paragraphs with a blank line. `code` and `**bold**` are the only markup.

### Diagrams

A diagram is `{ "title", "mermaid", "caption" }`, drawn with Mermaid in the page's colours.
Use one where a picture holds what prose cannot keep in the reader's head:

| Type | For |
| --- | --- |
| `sequenceDiagram` | a request or job that crosses several parts in order |
| `flowchart` | branching logic or a pipeline |
| `stateDiagram-v2` | something with a lifecycle of statuses |
| `classDiagram` | new types and how they relate |
| `erDiagram` | tables and relations a migration changes |

Use the real names from the code, and keep labels short. Quote a label that holds
punctuation: `A["send(invoice)"]`. The page sets colours and links itself, so a diagram holds
no `click`, `link` or `callback` statements and no `%%{init}%%` directives. Most branches
need one or two diagrams in the overview and few in the steps.

Done when every changed file appears in exactly one group, and every file of a main or side
step sits inside a map part.

## Step 5 — Build

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/tour.py build --base BASE \
  --tour SCRATCHPAD/branch-tour/<branch>.json --out SCRATCHPAD/branch-tour/<branch>.html
```

`build` rejects the tour when a changed file is missing or listed twice, a path is not a
changed file, a required field is empty, a focus range is outside the diff, a map path is
not repo-relative or is unknown to git, a main or side file sits in no map part, or a
diagram does not start with a supported type or carries links of its own. It prints every problem at once; fix the
JSON and build again.

Mermaid syntax is checked only when the page draws it: a diagram that fails shows the error
and its source in place of the picture.

Done when it prints `Wrote …`.

## Step 6 — Publish

Publish the page with the Artifact tool:

- `file_path`: the built `.html`
- `capabilities`: `{"db": {}}`, which keeps the seen marks with the tour
- `description`: one sentence, e.g. "Walkthrough of the 23 files changed on
  feat/invoice-reminders, from the big picture down to each diff."
- `icon`: `code` on a first publish

When step 1 printed a `previous tour URL`, update that artifact instead: read it first
(`action: "read"`, `url`), then publish with that `url` and without `icon`. Seen marks carry
over for every file whose diff has not changed; files that changed since start unseen again.

After a first publish, remember the URL so the next run updates the same page:

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/tour.py remember URL
```

## Step 7 — Hand over

Reply with the link, the summary, the step titles in order, and one line per side or chore
group saying why it sits outside the main story.
