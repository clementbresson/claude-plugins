# The bar

A finding is reported only when it clears **the bar**. The reader is a senior developer about
to comment on a colleague's pull request: each finding costs them a comment and the colleague
a fix, so each one must be worth both. Precision beats recall. One false alarm costs more trust
than one missed nit.

## Clearing the bar

All four must hold.

1. **Introduced by this PR.** The diff adds the problem, or makes an existing one reachable or
   worse. Code the PR neither changes nor newly calls is out of scope, however bad it is.
2. **Real.** It follows from the code at the PR head, checked through every link of the
   **chain**: the facts, each one read in the code, that lead from the change to the
   consequence. A name, a comment or a type hint is not proof of behavior. The code is.
3. **It will happen.** It has a **trigger**: who or what does what, with which data, in a
   situation the product really meets. That means real users, the rows already in the
   database, the real deploy order, the concurrency the system really has. It is no trigger
   when upstream validation already blocks the input, when the runtime cannot produce the
   interleaving, or when the failure is one the rest of the codebase treats as impossible.
4. **It matters.** It is one of the kinds below, at one of the two severities.

## Kinds

- **broken**: a wrong result, a crash, data loss or corruption, a caller or contract left
  broken (signature, response shape, event payload, schema), a migration that fails or loses
  data on existing rows, a feature that stops working, an error swallowed so the failure goes
  unseen, or behavior contrary to what the PR description or a linked issue says it should do.
- **security**: something an actor can exploit with access they really have. Examples: a
  reachable path with missing or weaker authentication or authorization, one user or tenant
  reaching another's data, injection (SQL, shell, template, HTML, path), a server-side request
  to a URL the caller controls, an open redirect, mass assignment, secrets or personal data
  exposed in code, logs, errors, responses or the client bundle.
- **performance**: a cost that grows with real volume on a path that runs often. Examples: a
  query or remote call per item of a loop, an unbounded query or payload on a growing table, a
  new filter or sort on a large table with no index for it, heavy work moved into a request
  or render path, a leak in a long-lived process. State the volume and why it is real.
- **rule**: a clear violation of a written rule that applies to this file (CLAUDE.md,
  AGENTS.md, CONTRIBUTING, an ADR, a style guide). Quote the rule and name its file.
- **pattern**: the codebase has an **established** way to do this exact thing, and the PR does
  it another way. That covers a second library, abstraction, file layout, data access, error
  handling, validation or state style, or a re-implementation of a helper, component, type or
  service that already exists and fits. Established means used in several places and still
  the current way. A new mechanism the codebase has no equivalent of counts too: a new
  layer, framework or cross-cutting mechanism. Either is a finding unless a human asked for
  it in the PR description, a linked issue or the repo's docs. Name the existing way and where
  it lives.

## Severity

- **blocker**: must change before merging. Broken behavior on a main path, security, data
  loss, a migration risk.
- **major**: should change before merging. Performance, rule, pattern, or broken behavior with
  a limited and recoverable impact.

There is nothing lower. A finding that is not at least major has not cleared the bar.

## Below the bar

These stay out, even when true:

- style, naming taste, formatting, comment or doc wording, "could be simpler";
- missing tests, unless a written rule requires them;
- defensive checks for cases that have no trigger;
- what the repo's linter, type checker, formatter or test suite will report;
- a limitation the PR states openly, unless it is security or data loss;
- a choice between two ways that the codebase already uses side by side.
