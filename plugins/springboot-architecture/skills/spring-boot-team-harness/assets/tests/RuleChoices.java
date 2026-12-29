package {{TEST_PACKAGE}};

import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.lang.ArchRule;
import com.tngtech.archunit.lang.EvaluationResult;
import java.io.File;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.Collection;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * What the team decided about the harness's rules, and the build and configuration problems it tolerates.
 *
 * <p>{@code src/test/resources/harness-rules.properties} holds the team's exceptions, one a line:
 * {@code <rule>=<level> <reason>}. A rule it doesn't name is {@code new-only}, but for the sets below.
 *
 * <p>The build and configuration problems recorded in {@code src/test/resources/harness_store}, one file per rule, are
 * older than the harness. Only the harness's baseline.py writes a rule's record, once; a fixed problem drops out of it on
 * the next run. Without a record, every problem fails.
 */
final class RuleChoices {

    /** Whether a rule fails on everything, on what its record doesn't hold, or only reports. */
    enum Level {
        ERROR,
        NEW_ONLY,
        WARN
    }

    private record Choice(Level level, String reason) {}

    private static final Path FILE = Path.of("src/test/resources/harness-rules.properties");

    /** Stricter than a properties file, so that this, baseline.py and the check in CI read each line the same way. */
    private static final Pattern LINE = Pattern.compile("([A-Za-z0-9]+\\.[A-Za-z0-9-]+)=(error|new-only|warn)(?: (.*))?");

    /** A recorded race is still a race, and a recorded leak still leaks: these fail on everything unless set to warn. */
    private static final Set<String> NEVER_RECORDED = Set.of(
            "BuildSetupTests.parallelSettingsLiveInOneFile",
            "CodeRulesTests.springTestsHoldTheContextLock",
            "CodeRulesTests.testsThatChangeGlobalStateHoldItsLock",
            "LogLeakCheck.bearer-token",
            "LogLeakCheck.credential",
            "LogLeakCheck.email-address",
            "LogLeakCheck.jwt");

    /** These can't tell a mistake from a call that never happens or is safe, so they only report until the team sets them to error. */
    private static final Set<String> REPORTED =
            Set.of("CodeRulesTests.messagesWaitForTheCommit", "CodeRulesTests.transactionsDontReachRemoteCalls");

    private static final Path STORE = Path.of("src/test/resources/harness_store");

    private static final boolean RECORDING = Boolean.getBoolean("harness.store.record");

    private static final List<String> MISTAKES = new ArrayList<>();

    private static final Map<String, Choice> CHOICES = read();

    /** One file per rule at warn that found something, for whoever doesn't see the output of a passing test. */
    private static final Path WARNINGS = Path.of(System.getProperty("harness.warnings", "target/harness-warnings"));

    private static final Map<String, List<String>> WARNED = new HashMap<>();

    private static final int MOST_IN_THE_SUMMARY = 50;

    static {
        // A rule the team took off warn no longer reports, so its last file would stay. A mistake says nothing about levels.
        File[] reported = WARNINGS.toFile().listFiles();
        for (File file : reported == null ? new File[0] : reported) {
            if (MISTAKES.isEmpty() && !warns(file.getName().replaceFirst("\\.txt$", ""))) {
                file.delete();
            }
        }
    }

    private RuleChoices() {}

    private static Map<String, Choice> read() {
        Map<String, Choice> choices = new HashMap<>();
        // Some Windows tools put a byte order mark first.
        List<String> lines = Files.exists(FILE) ? contents(FILE).replaceFirst("^\\uFEFF", "").lines().toList() : List.of();
        for (int i = 0; i < lines.size(); i++) {
            String line = lines.get(i);
            if (line.isBlank() || line.startsWith("#")) {
                continue;
            }
            String place = "harness-rules.properties, line " + (i + 1) + ": ";
            Matcher choice = LINE.matcher(line);
            if (!choice.matches()) {
                MISTAKES.add(place + "write <rule>=<level> <reason>, with the level error, new-only or warn and no other "
                        + "spaces before the reason: " + line);
                continue;
            }
            String rule = choice.group(1);
            Level level = Level.valueOf(choice.group(2).toUpperCase().replace('-', '_'));
            String reason = choice.group(3) == null ? "" : choice.group(3).strip();
            if (level == Level.NEW_ONLY && (NEVER_RECORDED.contains(rule) || REPORTED.contains(rule))) {
                MISTAKES.add(place + rule + " has no record of older problems, so new-only can't work. Set it to error or warn");
            } else if (choices.putIfAbsent(rule, new Choice(level, reason)) != null) {
                MISTAKES.add(place + rule + " is already set above. Keep one line");
            }
        }
        return choices;
    }

    private static String contents(Path file) {
        try {
            return new String(Files.readAllBytes(file), StandardCharsets.UTF_8);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** What is wrong with the team's file. A line nobody can read must fail: ignoring it would drop a decision. */
    static List<String> mistakes() {
        return List.copyOf(MISTAKES);
    }

    /** The rules the team's file names that no test here reads: misspelt, not installed, or in an older edited test. */
    static List<String> unread() throws IOException {
        if (CHOICES.isEmpty()) {
            return List.of();
        }
        try (Stream<Path> files = Files.walk(Path.of("src/test/java"))) {
            // This file names the rules without a record, installed or not.
            String tests = files.filter(file -> file.toString().endsWith(".java") && !file.endsWith("RuleChoices.java"))
                    .map(RuleChoices::contents)
                    .collect(Collectors.joining());
            return CHOICES.keySet().stream()
                    .filter(rule -> !tests.contains('"' + rule + '"'))
                    .sorted()
                    .toList();
        }
    }

    /**
     * The level of a rule. Every rule stops at a file with a mistake in it: a team that edited its BuildSetupTests before
     * choices existed has no test of its own for that.
     */
    static Level level(String rule) {
        if (!MISTAKES.isEmpty()) {
            throw new IllegalStateException(String.join("\n", MISTAKES));
        }
        if (CHOICES.containsKey(rule)) {
            return CHOICES.get(rule).level();
        }
        return REPORTED.contains(rule) ? Level.WARN : NEVER_RECORDED.contains(rule) ? Level.ERROR : Level.NEW_ONLY;
    }

    /** Whether the team only wants to hear of it. While the file has a mistake in it, nothing is let through. */
    static boolean warns(String rule) {
        return MISTAKES.isEmpty() && level(rule) == Level.WARN;
    }

    /**
     * Reports what a rule at warn found: one line when the team gave its reason, everything while it is undecided. Call it
     * on a clean result too, which removes the file an earlier run left. A test can check one rule twice.
     */
    static synchronized void warn(String rule, Collection<String> problems) {
        List<String> all = WARNED.computeIfAbsent(rule, first -> new ArrayList<>());
        all.addAll(problems);
        try {
            Path file = WARNINGS.resolve(rule + ".txt");
            if (all.isEmpty()) {
                Files.deleteIfExists(file);
            } else {
                Files.createDirectories(WARNINGS);
                Files.write(file, report(rule, all));
            }
            if (!problems.isEmpty()) {
                List<String> report = report(rule, problems);
                report.forEach(RuleChoices::print);
                showOnGitHub(report);
            }
        } catch (IOException e) {
            print("couldn't write the warnings of " + rule + ": " + e);
        }
    }

    /** What to decide or what was accepted, then each problem while it is undecided. */
    private static List<String> report(String rule, Collection<String> problems) {
        String reason = CHOICES.containsKey(rule) ? CHOICES.get(rule).reason() : "";
        if (!reason.isEmpty()) {
            return List.of(rule + ": " + problems.size() + " accepted: " + reason);
        }
        List<String> report = new ArrayList<>();
        report.add(rule + ": " + problems.size() + " to decide on. Fix them, or accept them with "
                + (CHOICES.containsKey(rule) ? "a reason on its line" : "the line " + rule + "=warn <reason>") + " in " + FILE.getFileName());
        problems.stream().flatMap(String::lines).forEach(line -> report.add("  " + line));
        return report;
    }

    /** On the workflow run's page, with no change to the team's workflow. */
    private static void showOnGitHub(List<String> report) throws IOException {
        String summary = System.getenv("GITHUB_STEP_SUMMARY");
        if (summary == null || summary.isBlank()) {
            return;
        }
        String shown = "- Team harness: " + report.get(0) + "\n";
        if (report.size() > 1) {
            System.out.println("::warning title=Team harness::" + report.get(0));
            int left = report.size() - 1 - MOST_IN_THE_SUMMARY;
            shown += report.stream().skip(1).limit(MOST_IN_THE_SUMMARY)
                    .collect(Collectors.joining("\n", "\n```text\n", (left > 0 ? "\n  and " + left + " more" : "") + "\n```\n\n"));
        }
        Files.writeString(Path.of(summary), shown, StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    }

    static void print(String warning) {
        System.out.println("[WARNING] harness: " + warning);
    }

    /** The ArchUnit rule as the team wants it: failing on everything, on what isn't recorded, or never. */
    static ArchRule chosen(String rule, ArchRule archRule) {
        Level level = level(rule);
        return level == Level.NEW_ONLY && !NEVER_RECORDED.contains(rule)
                ? HarnessSupport.frozenIfRecorded(archRule)
                : new Unfrozen(rule, level, archRule);
    }

    /** A rule at error or warn: its record tolerates nothing, but what is fixed still drops out of it. */
    private record Unfrozen(String id, Level level, ArchRule rule) implements ArchRule {

        @Override
        public void check(JavaClasses classes) {
            boolean recording = RECORDING || Boolean.getBoolean("archunit.freeze.store.default.allowStoreCreation");
            ArchRule recorded = recording ? rule : HarnessSupport.frozenIfRecorded(rule);
            if (recorded != rule) {
                recorded.evaluate(classes);
            }
            try {
                rule.check(classes);
                if (level == Level.WARN) {
                    warn(id, List.of());
                }
            } catch (AssertionError violated) {
                if (level == Level.ERROR) {
                    throw violated;
                }
                // The first line names the rule; an indented one explains the violation above it.
                warn(id, violated.getMessage().lines().skip(1).filter(line -> !line.startsWith(" ")).toList());
            }
        }

        @Override
        public ArchRule because(String reason) {
            return new Unfrozen(id, level, rule.because(reason));
        }

        @Override
        public ArchRule allowEmptyShould(boolean allowed) {
            return new Unfrozen(id, level, rule.allowEmptyShould(allowed));
        }

        @Override
        public ArchRule as(String description) {
            return new Unfrozen(id, level, rule.as(description));
        }

        @Override
        public EvaluationResult evaluate(JavaClasses classes) {
            return rule.evaluate(classes);
        }

        @Override
        public String getDescription() {
            return rule.getDescription();
        }
    }

    /**
     * What a rule found: the place and the kind of mistake, which the record keeps, and what to tell the developer. The
     * key leaves out whatever changes without a new mistake, such as the advice or the number of jobs, and any value
     * that could be a secret.
     */
    record Problem(String key, String message) {

        Problem(Path file, String what, String message) {
            this(file.toString().replace('\\', '/') + "|" + what, message);
        }
    }

    /**
     * The messages of the problems that fail the build: at new-only, those the rule's record doesn't hold. Call it on a
     * clean result too: a problem that is fixed and comes back is new, whatever the level was when it was fixed. Two
     * problems with one key need two lines in the record.
     */
    static List<String> unrecorded(String rule, List<Problem> problems) throws IOException {
        Level level = level(rule);
        Path record = STORE.resolve(rule + ".txt");
        if (level == Level.NEW_ONLY && RECORDING && Files.notExists(record)) {
            write(record, problems.stream().map(Problem::key).toList());
            return List.of();
        }
        List<String> recorded = Files.exists(record) ? Files.readAllLines(record) : List.of();
        List<String> fixed = HarnessSupport.withCommitted(record, recorded);
        List<String> stillPresent = new ArrayList<>();
        List<String> unrecorded = new ArrayList<>();
        for (Problem problem : problems) {
            if (fixed.remove(problem.key())) {
                stillPresent.add(problem.key());
            } else {
                unrecorded.add(problem.message());
            }
        }
        if (!fixed.isEmpty() || stillPresent.size() > recorded.size()) {
            write(record, stillPresent);
        }
        if (level == Level.NEW_ONLY) {
            return unrecorded;
        }
        List<String> messages = problems.stream().map(Problem::message).toList();
        if (level == Level.ERROR) {
            return messages;
        }
        warn(rule, messages);
        return List.of();
    }

    // An empty record stays: it tells a rerun of baseline.py that the rule's older problems were already taken.
    private static void write(Path record, List<String> keys) throws IOException {
        Files.createDirectories(STORE);
        Files.writeString(record, keys.stream().sorted().map(key -> key + "\n").collect(Collectors.joining()));
    }
}
