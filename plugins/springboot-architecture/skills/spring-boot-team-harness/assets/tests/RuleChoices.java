package {{TEST_PACKAGE}};

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.stream.Collectors;

/**
 * The build and configuration problems the team tolerates. Those recorded in {@code src/test/resources/harness_store},
 * one file per rule, are older than the harness. Only the harness's baseline.py writes a rule's record, once; a fixed
 * problem drops out of it on the next run. Without a record, every problem fails.
 */
final class RuleChoices {

    private static final Path STORE = Path.of("src/test/resources/harness_store");

    private static final boolean RECORDING = Boolean.getBoolean("harness.store.record");

    private RuleChoices() {}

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
     * The messages of the problems the rule's record doesn't hold. Call it on a clean result too: a problem that is
     * fixed and comes back is new. Two problems with one key need two lines in the record.
     */
    static List<String> unrecorded(String rule, List<Problem> problems) throws IOException {
        Path record = STORE.resolve(rule + ".txt");
        if (RECORDING && Files.notExists(record)) {
            write(record, problems.stream().map(Problem::key).toList());
            return List.of();
        }
        List<String> fixed = Files.exists(record) ? new ArrayList<>(Files.readAllLines(record)) : new ArrayList<>();
        List<String> stillPresent = new ArrayList<>();
        List<String> unrecorded = new ArrayList<>();
        for (Problem problem : problems) {
            if (fixed.remove(problem.key())) {
                stillPresent.add(problem.key());
            } else {
                unrecorded.add(problem.message());
            }
        }
        if (!fixed.isEmpty()) {
            write(record, stillPresent);
        }
        return unrecorded;
    }

    // An empty record stays: it tells a rerun of baseline.py that the rule's older problems were already taken.
    private static void write(Path record, List<String> keys) throws IOException {
        Files.createDirectories(STORE);
        Files.writeString(record, keys.stream().sorted().map(key -> key + "\n").collect(Collectors.joining()));
    }
}
