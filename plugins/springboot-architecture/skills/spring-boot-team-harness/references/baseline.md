# The baseline: recording what fails today

`baseline.py` lets a project adopt the gates without fixing all its old code first.

## What it records

Run `python3 ${CLAUDE_SKILL_DIR}/scripts/baseline.py .`. With NullAway on, it marks each method and constructor NullAway rejects today `@NullUnmarked` (the whole class when an error sits outside a method, such as a field initialised to `null`), records today's `CodeRulesTests`, `DesignRulesTests` and `UnusedCodeTests` violations in `src/test/resources/archunit_store`, today's `BuildSetupTests` and `ConfigurationKeysTests` problems in `src/test/resources/harness_store`, one file per rule, and today's module-boundary violations in `src/test/resources/modulith_store`. New code, and the rest of a class with a marked method, are checked in full, and a fixed violation drops out of the record. NullAway skips all of a marked method or class, including code added to it later, so remove `@NullUnmarked` once the code is fixed; the project skill `harness-gates` tells agents to try when they change one.

The record accepts real bugs along with clean-up work, so fix those first (step 2 of [On an existing codebase](../SKILL.md#on-an-existing-codebase)) and look at what is left before committing it: show the user the count per rule. Large clean-ups can stay recorded: `Clock`, shared test configuration, module boundaries, `@NullUnmarked` marks. A rule is fully in force once its file in `archunit_store`, which `stored.rules` names, is empty; name in the result each runtime rule that still has violations recorded. `baseline.py` lists the recorded build and configuration problems by rule. Go through each with the user: some are trade-offs a team may accept, such as H2 in the tests, others are open doors, such as an actuator endpoint on the public port or a stand-in default in shipped config, which you fix instead of recording.

## What the team decides

The team can set a rule's level in `src/test/resources/harness-rules.properties`: `error` fails on everything, `new-only` on what isn't recorded, `advice` reports what isn't recorded, `warn` reports everything. The rules whose mistakes break production, and the one on `@Disabled` tests, fail the build by default; the rest are `advice`. The first `baseline.py` run sets the trade-offs it finds to `warn` and lists them under "To decide with the team": H2 in the tests, tests without the migrations, a schema of their own for the tests, and email addresses in the logs. Ask the user about each, by name: write the reason they give on its line, or fix it and delete the line. A line without a reason stays an open question, printed on every run. A later run changes no level. See [Choosing a rule's level](apply-options.md#choosing-a-rules-level).

## What has no record

`LogLeakCheck` has no record, and `baseline.py` doesn't run it, so fix what it reports before `verify` can pass. The same goes for what `baseline.py` prints under "Not recorded": Error Prone's errors, which stop the compile, the two test-lock rules, and a parallel setting in the build file. `LogLeakCheck` fails the project's own tests where the code logs an email address or a credential: log the internal id there, and search for the same log call in code no test reaches.

## When it stops

When a build fails, `baseline.py` names the known causes it finds in the output (a Lombok too old for the JDK, a test JVM out of heap or killed) and saves the whole output to `target/harness-build.log` (`build/` on Gradle). It also stops when the test reports don't name a rule, which a passing build hides: something leaves the tests out, such as `skipTests` or a test group in the build file. Last, it checks that the project's own build, with its default profiles, compiles with the harness and would run every rule: on Maven it stops and names the classes that Surefire's `<includes>` or a tag leaves out. If CI runs another command or profile, check that one yourself. Never report a baseline that stopped there as done. A rule the reports call skipped, such as one with `@Disabled`, doesn't stop it: it is listed under "Not checked", so name it to the user.

With `--guardrails`, the Stop hook only blocks on problems in files the agent changed, but until `verify` is green it can't fully check those either.

## After an update, and accepting everything

When an update of the harness adds rules, run `baseline.py` again: a rule the record doesn't list fails on existing code too, and the rerun records only the new rules' violations. For a rule checked before, clean or not, a new violation stops it unless the rule is at `advice`, and it leaves every record as it was (`@NullUnmarked` marks it already made stay in the code); new code NullAway rejects stops it too, unless NullAway's version or the packages it checks changed. It adds none to an existing `modulith_store`, so when an update adds a module check that fails on existing code, delete that file once the team agrees and rerun, which accepts everything its checks find that day.

Only when the team decides to accept everything there is today, run it with `--adopt`, which starts all records over; ask first. With `--guardrails`, the pull request then needs the `harness-rule-change` label, since it adds to a record. A rule whose reason was reworded keeps its record, since the record is matched on what the rule checks, the text before "because"; one whose check text changed counts as new.
