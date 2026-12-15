---
name: orca-finish-task
description: Finish an Orca worktree in one step: squash its work into one commit, land it on the main checkout's branch, push, update the local branch, then delete the worktree and run the repo's cleanup.
disable-model-invocation: true
argument-hint: "[worktree or branch name]"
---

# Finish a task

The user wants to finish this worktree: $ARGUMENTS

Finishing is the user's act. You write the commit message and open a terminal tab, and the user approves the plan in that
tab. The script refuses agent sessions, so you never run `run` yourself, and you never answer its question, with
`orca terminal send` or any other way.

`FINISH` below is `bash ${CLAUDE_SKILL_DIR}/scripts/finish-task.sh`.

## 1. Find the worktree

Run `FINISH show [name]` from the repo, with the name from the request if there is one. With no name it takes the current
linked worktree, or the only one the repo has. It prints the worktree's path, branch, target, conflicts with the target,
commits and uncommitted work.

If several worktrees fit, ask the user which one. On any other refusal, stop and give the user the reason. Don't do the
landing some other way.

## 2. Clear the conflicts

`show` merges the work, uncommitted changes included, with the tip of the target, as the finish will, and names every
file that conflicts. Resolve them all in the worktree before you go on: the user must never approve a finish that stops
on them. `open` refuses while any remain.

1. Commit the worktree's uncommitted work on its branch, or the merge may refuse to start. The finish squashes every
   commit into your message anyway.
2. In the worktree, run the `git merge` that `show` prints. One merge resolves the conflicts of all the commits at once,
   and the squash leaves no trace of it.
3. Resolve a conflict yourself when it is trivial: both sides plainly combine without choosing between them, like
   additions next to each other, both sides' imports, or an edit to code the other side only moved. For any other, show
   the user both sides and the resolution you would pick, and wait for the answer. Never drop a side's change unasked.
4. Commit the merge, then run `show` again, since the target may have moved meanwhile. Go on only once it reports none.

If `show` says it can't check, go on: the finish still stops before pushing if there are conflicts.

## 3. Write the commit message

The commit holds everything the worktree has, committed or not, so describe all of it. Read the diff, the commits above and
the worker's report if you have one, and match the style of `git log` on the target: subject, and a body when the why needs
one. Write it to a new file outside the repo, such as in your scratchpad, with your file-writing tool. Never write it
through a shell command: hooks that scan commands would read the message as one.

Before opening the tab, tell the user about anything that shouldn't be in the commit: secrets, stray files, debug output, or
a `WARNING` line from `show`. Don't remove anything yourself.

## 4. Open the tab

```
FINISH open <worktree path> <message file>
```

This opens a tab in the main checkout. It shows the full plan, with the commit message, and changes nothing until the user
answers `y` there.

Tell the user the tab is open and what answering `y` does: squash, push to the target, update the local target, run the
archive hook, then delete the worktree, its terminals and its branch. Your job ends here. If the user reports a stop, read
what the script printed: every stop says what stands, and running the same command again picks up from there.
