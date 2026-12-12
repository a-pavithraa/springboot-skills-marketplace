# Clearing @NullUnmarked marks

`baseline.py` marks each method and constructor NullAway rejected `@NullUnmarked`, which switches NullAway off for that method; an error outside a method, such as a field initialised to `null`, marks the whole class. `scripts/fix_nullaway.py` clears the marks in bulk. On a real codebase most of the errors behind them were callers passing `null` to a record component, and one `@Nullable` on the component settles every call site at once. Each `@Nullable` widens a **contract**: everyone who reads the component must now handle null. Treat each proposal as a decision to check.

Take one package per branch and per pull request.

1. **Preview.** Run `python3 ${CLAUDE_SKILL_DIR}/scripts/fix_nullaway.py . --only <package>`. It changes nothing. It prints:
   - the proposed record components, each with how many errors it settles;
   - the rest, one line per parameter or method, with up to three call sites each.

   Done when you have both lists.
2. **Judge each proposed component.** Open the record and the call sites that pass `null`.
   - Accept when absence is a real state of the data, such as an optional field or a value not known yet.
   - Reject when the `null` comes from a bug, such as a lookup that found nothing or a result nobody checked. Fix those callers so they pass a value.

   Preview again after fixing callers. Done when you accept the contract of every component the preview still proposes.
3. **Apply.** Run the same command with `--apply --mark-new`. It:
   - adds the annotations;
   - compiles with NullAway alone;
   - puts back the mark on each class that still fails;
   - marks each class that fails only now, because it reads a component that is now `@Nullable`;
   - formats the files it changed.

   On any other failure it reverts everything and prints why. Done when it ends with `Next:`.
4. **Fix the reads.** Each line under `Classes with new NullAway errors` is a place that uses a value that can now be null without checking it: a possible NullPointerException. Handle the null at that line: use a default, return early, or reject it where the data enters the system. A default is safe only when nothing can tell it from a real value: where zero, an empty string or an empty list is itself a real value (a measured average of 0, an empty basket), `value == null ? 0 : value` compiles and changes what the data says, so pass the absence on instead. The record's Javadoc and its factory methods say which: a record that sets `null` on purpose has already decided. Then remove the class's mark and compile. Done when each listed class has lost its mark, or has it back with a one-line reason in your report.
5. **Work the rest.** Each line of the rest is one decision: make that parameter or return `@Nullable` and handle it in the method, or fix the callers that pass `null`. Start with the line that has the most call sites. Each `@Nullable` return makes its readers fail next, so work in rounds: edit, preview again, repeat.
   - A record filled from a `ResultSet` never shows up here: JDBC's getters carry no nullness, so NullAway takes every column as non-null. Read the table's migration and make each component `@Nullable` whose column lacks `NOT NULL`.
   - When the preview prints `Nothing else.`, run `--apply` to take off the marks the package no longer needs.
   - When the preview lists nulls the package passes into methods still marked `@NullUnmarked`, NullAway isn't checking those calls yet. Make the callee's parameter `@Nullable` and take off its mark, or fix the caller.

   Stop when the preview prints `Nothing else.` or the change outgrows one reviewable pull request, and list what's left.
6. **Verify.** Run `./mvnw verify`, or `./gradlew build` on Gradle. Done when it passes.
7. **Report:**
   - the components you accepted and rejected, with the reason for each;
   - the classes cleared and the classes still marked;
   - the decisions left from step 5.

   `harness-integrity.yml` fails a pull request that adds `@NullUnmarked`. If step 4 left a new mark, say so: a maintainer has to add the `harness-rule-change` label. Ask the user before you push.
