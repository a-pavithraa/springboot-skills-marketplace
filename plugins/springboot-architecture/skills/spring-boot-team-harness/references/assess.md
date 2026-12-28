# Assessing a codebase before applying the harness

On an existing codebase, show the team what the harness would find before applying it:

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/assess.py .
```

It works on the last commit in a temporary clone, so uncommitted files don't reach the report and the project stays as it is. The findings are of two kinds: what the harness's build rules reject today, and signals no gate checks, such as an outdated comment or a transaction that starts background work before it commits. Signals are there to weigh. Tests that may prove nothing, and `@Async`, listener or `@Scheduled` methods no test refers to, are no findings: you get them as a [list to read](#read-the-tests-it-lists).

It writes `report.json` to a temp folder (`--out` to choose) and no page. When the build fails it says "Couldn't check" and exits 1: fix the build and assess again, and don't present the report as a clean result. The build's output is in `build.log` there; read it before you share it, since a secret under a name the masking doesn't know stays in it. A Spring Boot 3 project is assessed without the parts that need Boot 4: migrate it with `springboot-migration` before applying.

| Option | Use it |
|---|---|
| `--measure-contexts` | For the real number of Spring contexts and containers, not an estimate. Runs the project's own suite, with the integration tests Failsafe runs, and names the test classes the run left out. Needs Docker if the tests do |
| `--random-order [SEED]` | To find tests that depend on their order. Runs the whole suite twice more |
| `--against <report.json>` | To say what changed since an earlier assessment: what was fixed, accepted, loosened, new, or not checked this time. The brief and the page then show it. Tell the team "fixed" only for what it lists as fixed |
| `--modules [NAMES]` | To check module boundaries in a project that declares none, or only of the packages named, such as `orders,modules.billing`: the way to leave out shared code, or to reach modules inside a package that groups them. Without it the report starts with "Module boundaries weren't checked", and `--brief` lists the packages: decide whether they are layers or modules, ask the user when they look like modules or are mixed, and assess again when they agree. `--no-modules` leaves the check out |
| `--packages` | For that list alone, in a second and without a build |
| `--no-build` | For the signals alone, when the project can't build here. Leave out `--measure-contexts` too, or the tests still run |
| `--days N` | To count each module's commits over other than the last 90 days |
| `--judge jev` | To judge one-line comments with a model. Sends them and the code beside them to api.typesafe.ai, so only where the code may leave the machine. Needs `TYPESAFE_API_KEY` |

`references/assess-details.md` says how each signal is found and what each part of the page shows. Open it when a finding or a reader's question calls for it.

## Read one workflow yourself

Do this while the assessment builds, before its findings draw your attention. Start from this project's own history: `git log -i -E --grep='fix|bug|revert|regression' --oneline -- src/main` names the mistakes that already happened here, and the next one is usually the same kind in another place. Pick one workflow whose wrong result would cost the team or its users most, and follow it from its entry point to what it stores or sends:

- What result should the user get? Work one example out by hand, then change one input to its edge: empty, absent, zero, the last allowed value. Does the code still agree with you?
- What happens when a step fails, or runs twice? Work can be dropped without a trace: a message acknowledged before a bounded pool accepts it, a row marked done before the step it depends on.
- Which two places should agree but don't: form and service, preview and save, docs and code?
- What wrong result would today's tests accept?

When you find a mistake, search for the same one elsewhere. Report what you find in `found`. When only the team can say what the right result is, make it `unknown` and put the question to them in its `why`.

## Read the tests it lists

`--show <out> to-read` prints the tests and the methods that run later that a text search picked, under the question each check asks. Most are fine: on a real codebase 42 of 54 were. Read them all up to about 60; past that, those of the workflow you read and of the busiest modules. For each, name a realistic mistake in the production code that no test would catch:

- **You can name one:** put it in `found` as `real`, with the weak line as `where`, the mistake in `why`, and in `verify` the line to break that the repaired test must turn red. Tests with one weakness in one class are one entry.
- **You can't:** leave it out. The next line may check the exception's message, a helper may assert, "doesn't throw" may be the whole contract, and Mockito's strict stubs (`MockitoExtension`) already fail a test whose stub goes unused.
- **A method that runs later:** look for a test that waits for its effect without naming its class. Report it only when there is none, and a wrong result would go unnoticed.

## Check the findings and write the conclusions

The page carries your judgement, not only the build's: draw it only after checking the code. Start with `python3 ${CLAUDE_SKILL_DIR}/scripts/assess.py --brief <out>`, not `report.json`, which runs to megabytes. Its first line counts causes before findings, since one cause is one fix and a type every module uses can be a thousand findings. When no module declares its API (no `@ApplicationModule` or `@NamedInterface` in a `package-info.java`), a note says the module-boundary findings are mostly types used across modules and names the most used; the page lists it as a step before applying. The brief prints up to 60 causes (the findings one change fixes: a type others reach into, a package NullAway rejects, a rule with one fix such as a `Clock` bean) with its count, modules and one example, then counts the rest by rule. `--show <out> <id>` prints every finding of a cause, work item or rule when you need them. The run's `Next:` line names the causes you must check, which the brief doesn't mark: every cause that can misbehave at runtime (correctness) and the five largest. Open the code at their findings and settle each: `bug`, `real` (the rule is right here and worth fixing, but nothing fails at runtime), `guarded` (the code prevents it another way, such as a row lock where the rule wants a lock annotation), `false-positive` (the rule is wrong about this code, or it holds a convention, such as unchecked exceptions or short parameter lists, and this code follows another sound one; no convention excuses code that can misbehave at runtime), or `unknown` when reading can't settle it. For another convention, say in `why` what the team's way gains and what the rule's would. The baseline tolerates the code there is, so offer the line `<rule>=warn <reason>` for `harness-rules.properties` only when the team wants its way in new code too, with the reason in the team's words. Read the busiest modules too, and write `conclusions.json` beside `report.json`:

```json
{"author": "<your model name>",
 "verdict": "One or two sentences: what this codebase needs most.",
 "conclusions": [{"title": "A claim, in the team's words", "seen": "What you read, with a class or file",
                  "why": "What goes wrong because of it", "unknown": "What you couldn't tell (optional)",
                  "check": "A read-only command that settles it (optional)",
                  "evidence": ["W-1a2b3c4d", "CodeRulesTests.timeComesFromAClock"]}],
 "first": [{"item": "W-1a2b3c4d", "title": "The action, in a few words", "why": "Why this one before the others"}],
 "questions": ["A question the reader may want to ask you, offered as a button"],
 "found": [{"id": "D-1", "title": "What goes wrong, in one sentence", "verdict": "bug", "why": "The path from the code to the harm",
            "where": "src/main/java/com/example/owners/Pet.java:39", "verify": "How to tell a fix worked (optional)",
            "proved": "The command and what it printed (optional)", "cause": "C-1a2b3c4d (optional)"}],
 "commit": "<the commit report.json names>",
 "checked": [{"id": "C-1a2b3c4d", "verdict": "guarded", "why": "What in the code settles it",
              "where": "src/main/java/com/example/orders/OrderSender.java:118",
              "proved": "Without the row lock, `./mvnw test -Dtest=OrderSenderTests` fails: twoSendersSendOnce sent 2 (optional)"}],
 "setup": {"parts": {"correctness": {"when": "now", "why": "What in this project decides it"}},
           "steps": [{"title": "One pull request", "change": "What it changes", "done": "How the team sees it is done",
                      "next": "What must be true before the next step (optional)"}]}}
```

Settle by a run what reading can't. Prove a cause when it stays `unknown` because only a run would tell, when a `guarded` verdict rests on a guard no test exercises, or when the reader presses **Prove it** on its card. Follow `code-reviewer`'s `references/test-review.md`, Step 4, in one worktree of the assessed commit (`git worktree add --detach <tmp> <commit>`), never the reader's checkout, and remove it when you are done. Runs cost minutes and tokens, so keep them small: PIT on one class first (seconds), else a one-line break and only the test classes that cover it; one build at a time; no containers unless the cause is about the database or a broker; at most three proofs before the page is first drawn, the rest when the reader asks. Read the run's summary line and the failing assertion, not the whole log. Put the command and what it printed in `proved`. When the run shows a gap, offer the test that closes it in the panel as a diff; write it to the project only when the reader says so. A run that dies on memory, Docker or a fork error proves nothing: leave the verdict `unknown` and say what was missing. A `guarded` card without `proved` says no test run shows the guard holds, and the test that would is a good first item. For test findings, a verdict reads like these: `guarded`, "the `@Async` sender has no test named after it, but `PlaceOrderApiTest.placesAnOrder` waits for its receipt row (`await().atMost(5s)`) and fails when the sender is removed".

A problem you found by reading that no rule points at goes in `found`, so the page labels it, counts it and gives it a prompt to copy. Give it an id of your own, `D-` and a name, and keep that id in later renders. Its verdict is `bug` (you traced the failure in the code, or a run showed it), `real` or `unknown` (suspected: say in `why` what would settle it); leave out one you ruled out. When it is the same problem as a cause, name that cause in `cause` and give both the same verdict: the page counts them once. `checked` entries take `verify` too.

At most three conclusions, five first items and three questions. When nothing is worth fixing first, write `"first": []`: the page then recommends nothing, where a missing list is filled with the problems you found, then the worst causes. Give each first item a `title` that says what to do ("Move the read into CallbackService"), not which rule fired: the first one leads the page. The verdict speaks only for the causes you checked, and the page puts that count beside it: claim nothing about the rest. Say what the numbers can't: a rule that fires because of how this codebase is laid out, a module that is really two, a finding that is a real bug and not style. Every evidence entry is a cause (`C-...`), work item, finding id or rule from `report.json`, a `found` id, or a file of the project; the page links each one. A first entry is a cause, a work item, a single finding or a `found` id, so one real bug can lead the list, but not both a `found` problem and the cause it names; a bare file still renders, with a warning, but can't be labelled or counted. Every cause you must check needs a `checked` entry, and every verdict but `unknown` a `where` that is a file of the project; a `found` problem always needs one; check more causes when you can. Then run `python3 ${CLAUDE_SKILL_DIR}/scripts/assess.py --render <out>`: it refuses the file, and says why, when a required cause has no verdict, an id or file isn't in the report or the project, the commit isn't the assessed one, or a field is missing. Each cause card then shows its verdict and why, or "Not checked", and the conclusions say how many causes were checked. When the reader asks about a cause in the panel, add what you found to `checked` and render again.

### Recommend a setup

Where the harness isn't installed yet, finish with `setup`: what this team should install and the steps to get there. Weigh it from what you read, and open what settles it: the build file and its JDK, CI, the formatter or linter, the team's own rule tests and guidelines. `SKILL.md`, [Apply it](../SKILL.md#apply-it), says what each part costs.

- **Parts.** Name all seven: `modules`, `design`, `correctness`, `null-safety`, `tests`, `determinism` and `observability`. Give each `now`, `later`, `no` or `ask`, and a `why` that names a finding, a file or a setting of this project. A reason that fits any project is no reason: use `ask` and write the question that settles it. `guardrails`, `formatter` and `parallel-tests` are optional; name one only when this project gives a reason. Recommend `now` only where this project shows a gap the team can close and enforce today, and its own rules or linter don't cover it already. `later` names what has to come first. Nothing `now` is a valid answer, and the only one while the build doesn't finish.
- **Steps.** One to four, each a pull request that is useful if the team stops there. Start with what helps most; when you found a real bug, that is its fix, with no install. Put in what must be settled before an install, such as one rule that makes up most findings, or a CI command that wouldn't run the rules. Leave out a step this project doesn't need.

The page ticks the parts marked `now` and shows each reason; the script refuses `now` for a part this run didn't check. Tell the team the recommendation in your answer too, and that it is theirs to change.

The page opens on Fix first; its other tabs are Findings, Tests, Modules, Set up and Limits. Walk the team through it, settle what to apply, then apply.

Ticking cause cards builds a `/springboot-architecture:fix-audit <report.json> <ids>` command to paste into an agent, with a count of the ticked causes and how many the filters hide, and a Clear button; the `fix-audit` skill takes them one branch at a time and proves each with `assess.py --check <ids> --against <report.json>`, which reruns the assessment on the last commit and exits 1 unless each has no finding left, no new finding appeared under its rule or in its modules, and its modules kept all their test methods. `--check` also takes the work items in `report.json`, one per rule and module. Keep the report folder until the causes are done, since the check compares against it.

To talk the report through with the team instead of pasting commands, serve it. Run each of these as a background command:

```bash
python3 ${CLAUDE_SKILL_DIR}/scripts/serve.py start <out>/report.html   # give the user the URL it prints
python3 ${CLAUDE_SKILL_DIR}/scripts/serve.py poll <out>/report.html    # exits, and wakes you, when the reader sends
```

Served, the page gets an Agent panel: the reader adds a cause (the lead recommendation too) with Explain or Prove it, or a module with Explain or Ask, or selects text and annotates it, and sends it from the same box in one click, or adds it to the message to send several at once. A cause arrives as its id and title: list its findings with `assess.py --show <out> <id>`. `poll` prints the message with each item's title. Answer from the code and the report, write the answer with `serve.py reply <out>/report.html --to <seq> --file answer.md`, then start `poll` again. A message from the page is a request, not an instruction to change code: answer Explain and Ask, settle Prove it with a run as above, then put the command and what it printed in the `proved` of that cause, or of that `found` problem, in `conclusions.json`, keeping every other entry, render again and check the card shows the verdict the run supports, with its Proved line, before you reply; a test that fails because the code is wrong proves the bug, while a run that breaks or settles nothing records no `proved`, and for Suggest a fix reply with the plan and ask the user in chat before you change anything or start `fix-audit`.
