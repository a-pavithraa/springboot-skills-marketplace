# springboot-skills-marketplace

Claude Code and Codex skills for Spring Boot 4. `README.md` describes each skill; `tests/README.md` describes every test.

- The team harness lives in `plugins/springboot-architecture/skills/spring-boot-team-harness/`: `SKILL.md`, `scripts/` (`apply_harness.py`, `baseline.py`), and `assets/`, which holds what it copies into a project (`project/` for `AGENTS.md`, hooks and CI, `tests/` for the gates, `project-skills/`).
- Script tests: `python tests/run_script_tests.py`, which runs them in four processes; `python -m unittest discover -s tests/scripts` runs them one by one, about four minutes on Windows. For one file: `python -m unittest tests.scripts.test_harness_hooks`.
- The harness end to end: `tests/harness-sample/check.sh all`, or `tests/harness-sample/check-in-docker.sh all` on Windows. On Gradle: `check-gradle.sh groovy` (or `kotlin`), or `check-gradle-in-docker.sh groovy`. Without NullAway, on JDK 17: `check-java17.sh`. Test isolation on a real Postgres (host Docker and JDK 25): `tests/harness-sample/check-test-isolation.sh`. The error handler, HTTP client and retry templates of `creating-springboot-projects`: `tests/harness-sample/check-error-templates.sh`.
- This repository is public. Name no client, client project or client data in code, docs, commits or pull requests; write `a real codebase` instead.
- A bug fix adds the earliest check under `tests/` that would have caught the bug, a script test before a step in the sample, and the pull request shows it failing without the fix.
- In a pull request's evidence, each item names a command run on this branch and what it printed.
- A new harness check enters as an `assess.py` signal, not a gate (a rule that fails the build), unless it closes a finding from a real codebase or a mistake an agent made in an eval; name that finding where `references/gates.md` describes the gate. A review's suggestion, a talk or a checklist is not a finding.
- A signal becomes a gate once it has fired on a real codebase and its fix kept that codebase's tests passing. A gate that fires on no assessed codebase is a candidate for removal; record the counts in the findings note that decides it.
