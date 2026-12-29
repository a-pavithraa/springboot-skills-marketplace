---
name: finish-change
description: How to finish a change in this project. Use when a change is finished, before it is committed, when the user asks to commit or to open a pull request, or before reviewing a branch.
---

# Finish a change

## Comments

Reread every comment the change adds and delete the ones a reader can do without. Write one only when deleting it would let the next reader make a mistake: a constraint the code can't show (an external system's behaviour, a limit, an ordering), or why the obvious alternative is wrong. Default to none, even where the code around you has more.

- Not on getters, constructors, private methods, or anything whose name says what it is. A record or DTO field gets one only for what its name can't say: when it is null or empty, or a meaning that depends on state. No `@param` or `@return` that repeats the name.
- Say each rule once, where it is enforced. A design decision longer than two sentences goes in the project's docs, with a one-line pointer in the code.
- Never describe what the code does, what changed ("now", "instead of", "fixed"), or a ticket or plan. Write one or two sentences as one connected thought, and update or delete comments your change makes untrue.

## Commit

- On a feature branch, when a change is finished and not committed, ask the user whether to commit it. Never commit on `main` or `master`, and don't push unless asked.
- Commit each logical step on its own, in the order a reviewer should read them, with a message that says what the step does and why. Each commit must compile and pass the rule tests.

## Pull request

1. Run the full `{{VERIFY}}`, unless it already passed on exactly this code.
2. Review the branch's changes with the `code-reviewer` skill if installed, in a fresh subagent where the tool has one. Search the repository's own code for code like what the branch adds, so a copy of existing logic shows up.
3. Re-trace each finding yourself; the reviewer's severity doesn't decide. Fix it when a normal user doing normal work would hit it, judged by how often times how bad; fix the class of bug, not the one line. Answer the rest in one line with the reason.
4. Review only the new changes. After two rounds, ask the user instead of starting a third.
5. Write the description, with the `pr` skill if installed. It says how the change was tested, what could break, and how to revert it, and lists every finding you didn't fix with its reason, so the user sees what was waved off.<!-- observability:begin --> If a new metric would have helped, ask for it there.<!-- observability:end -->
