package {{TEST_PACKAGE}};

import static org.assertj.core.api.Assertions.assertThat;
import static {{TEST_PACKAGE}}.ModuleBoundariesSupport.*;

import java.io.IOException;
import java.nio.file.Files;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.Isolated;

/**
 * Each direct subpackage of the application package is a module, or each package that MODULES names. Other modules may use only its top-level package
 * and its named interfaces; anything else is internal. Cycles between modules fail too, and so do modules that depend
 * on one their {@code allowedDependencies} leave out, OPEN modules that are more than a shared kernel, and named
 * interfaces that publish a module's layers instead of a capability.
 *
 * <p>Violations recorded in {@code src/test/resources/modulith_store} are older than the harness and tolerated. Only
 * the harness's baseline.py writes that record, once; a fixed violation drops out of it on the next run that passes.
 * Without the record, every violation fails.
 */
// Alone: while modules() has its property set, another test's ApplicationModules would take the named modules too.
@Isolated
@SuppressWarnings("NullAway")
class ModuleBoundariesTests {

    static final String RULE = "ModuleBoundariesTests.modulesRespectTheirBoundaries";

    // Packages under the application's, from apply_harness.py --modules. Empty: Spring Modulith finds the modules.
    static final List<String> MODULES = List.of({{MODULES}});
    static final List<String> NOT_MODULES = List.of({{NOT_MODULES}});

    @Test
    void modulesRespectTheirBoundaries() throws IOException {
        var violations = violations(modules());
        RuleChoices.Level level = RuleChoices.level(RULE);
        if ((level == RuleChoices.Level.NEW_ONLY || level == RuleChoices.Level.ADVICE)
                && Boolean.getBoolean("modulith.store.record") && Files.notExists(STORE)) {
            write(violations.keySet());
            return;
        }
        Set<String> before = Files.exists(STORE) ? Set.copyOf(Files.readAllLines(STORE)) : Set.of();
        Set<String> recorded = Set.copyOf(HarnessSupport.withCommitted(STORE, before));
        var stillPresent = recorded.stream()
                .filter(entry -> violations.keySet().stream().anyMatch(key -> Key.covers(entry, key)))
                .collect(Collectors.toSet());
        if (level == RuleChoices.Level.WARN) {
            RuleChoices.warn(RULE, violations.values());
        } else if (level == RuleChoices.Level.ERROR) {
            assertThat(violations.values()).as("module-boundary violations%s", cycleAdvice(violations.values())).isEmpty();
        } else {
            var unrecorded = violations.entrySet().stream()
                    .filter(violation -> recorded.stream().noneMatch(entry -> Key.covers(entry, violation.getKey())))
                    .map(Map.Entry::getValue)
                    .toList();
            if (level == RuleChoices.Level.ADVICE) {
                RuleChoices.warn(RULE, unrecorded);
            } else {
                assertThat(unrecorded)
                        .as("%d module-boundary violations are new (%d older ones are recorded in %s)%s",
                                unrecorded.size(), stillPresent.size(), STORE_PATH, cycleAdvice(unrecorded))
                        .isEmpty();
            }
        }
        // Last, so a run that fails leaves the record alone: undoing the change then passes again.
        if (!stillPresent.equals(before)) {
            write(stillPresent);
        }
    }
}
