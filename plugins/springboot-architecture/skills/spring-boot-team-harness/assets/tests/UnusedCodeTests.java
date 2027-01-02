package {{TEST_PACKAGE}};

import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.classes;
import static {{TEST_PACKAGE}}.RuleChoices.chosen;
import static {{TEST_PACKAGE}}.UnusedCodeSupport.*;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaField;
import com.tngtech.archunit.core.domain.JavaMethod;
import com.tngtech.archunit.core.domain.JavaModifier;
import com.tngtech.archunit.lang.ArchRule;
import java.util.Collection;
import java.util.HashSet;
import java.util.Map;
import java.util.TreeMap;
import org.junit.jupiter.api.Test;

/**
 * Code that is there and does nothing. Production methods that only tests call: dead code its tests keep alive, or an
 * internal opened up so a test can look inside. And features wired up halfway, which compile, pass their tests and look
 * finished: a setting nothing reads, a column nothing fills, a flag nothing checks, a status nothing sets. Not part
 * of the end-of-turn hook, because a service is often written and tested before anything calls it; by verify, before the pull request, everything the change added has a caller or goes. On a codebase
 * that baseline.py recorded, today's cases in src/test/resources/archunit_store are tolerated. If the record predates
 * this rule, every case fails until baseline.py runs again.
 */
@SuppressWarnings("NullAway")
class UnusedCodeTests {

    @Test
    void productionMethodsAreNotThereOnlyForTests() {
        ArchRule rule = classes()
                .that(DescribedPredicate.describe("are production classes",
                        type -> PRODUCTION.contains(type.getName()) && HarnessSupport.HANDWRITTEN.test(type)))
                .should(notHaveMethodsOnlyTestsCall())
                .because("nothing in production calls it. If this change is meant to call it, wire that up; "
                        + "otherwise test through the public behaviour and delete it. If the user asked for it and "
                        + "nothing is meant to call it yet, don't route existing code through it to pass this rule: "
                        + "stop and ask the user")
                .allowEmptyShould(true);
        chosen("UnusedCodeTests.productionMethodsAreNotThereOnlyForTests", rule).check(ALL);
    }

    @Test
    void settingsAreRead() {
        Map<String, String> unread = new TreeMap<>();
        for (JavaClass type : MAIN) {
            type.tryGetAnnotationOfType(CONFIGURATION_PROPERTIES)
                    .ifPresent(annotation -> collectUnread(type, prefix(annotation), "", unread, new HashSet<>()));
            for (JavaMethod method : type.getMethods()) {
                method.tryGetAnnotationOfType(CONFIGURATION_PROPERTIES).ifPresent(annotation ->
                        collectUnread(method.getRawReturnType(), prefix(annotation), "", unread, new HashSet<>()));
            }
        }
        chosen("UnusedCodeTests.settingsAreRead", halfWired("not declare settings nothing reads", unread)
                .because("whoever sets it changes nothing. Use it where the feature runs, with a test that a different "
                        + "value changes the outcome, or delete it with its lines in application.yml. If you can't "
                        + "tell what was meant, ask the user")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void columnsAreFilled() {
        Map<String, String> unset = new TreeMap<>();
        for (JavaField field : columns()) {
            if (!field.getRawType().isAssignableTo(Collection.class) && !field.getRawType().isAssignableTo(Map.class)
                    && writers(field).isEmpty() && !filledElsewhere(field)) {
                unset.put(name(field), "nothing sets it, so it always holds its default");
            }
        }
        chosen("UnusedCodeTests.columnsAreFilled", halfWired("not have columns nothing fills", unset)
                .because("every reader and every screen shows a value no one can change. Don't delete it on this alone: "
                        + "first check that no framework, migration, database default or other system fills it, which "
                        + "this rule can't always see. If one does, say so in the mapping: @Column(insertable = false, "
                        + "updatable = false), or @Immutable on the entity. If nothing does, add the write path, or "
                        + "delete the column and what reads it. If you can't tell what was meant, ask the user")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void flagsAreChecked() {
        Map<String, String> unchecked = new TreeMap<>();
        for (JavaField field : columns()) {
            JavaClass type = field.getRawType();
            if ((type.isEquivalentTo(boolean.class) || type.isEquivalentTo(Boolean.class))
                    && onlyShown(field) && !named(field, QUERIES) && !named(field, TEMPLATES)
                    && !(writers(field).isEmpty() && !filledElsewhere(field))) {
                unchecked.put(name(field), readers(field).isEmpty() ? "it is stored and nothing reads it"
                        : "it is stored and shown again, and no code acts on it");
            }
        }
        chosen("UnusedCodeTests.flagsAreChecked", halfWired("not store flags nothing checks", unchecked)
                .because("what it stands for never happens: a must-reset-password flag no login reads lets the "
                        + "temporary password work forever. Check it where it should take effect, with a test, or "
                        + "delete it. If you can't tell what was meant, ask the user")
                .allowEmptyShould(true))
                .check(MAIN);
    }

    @Test
    void statusesAreReached() {
        Map<String, String> unreached = new TreeMap<>();
        columns().stream()
                .filter(field -> !writtenByAnotherSystem(field))
                .map(JavaField::getRawType)
                .filter(type -> type.isEnum() && PRODUCTION.contains(type.getName()) && !PARSED.contains(type.getName()))
                .distinct()
                .forEach(type -> type.getFields().stream()
                        .filter(constant -> constant.getModifiers().contains(JavaModifier.ENUM))
                        .filter(constant -> constant.getAccessesToSelf().stream().allMatch(UnusedCodeSupport::isPlumbing))
                        .filter(constant -> !containsWord(SEEDS, constant.getName())
                                && !QUERIES.contains(type.getSimpleName() + "." + constant.getName())
                                && !QUERIES.contains("'" + constant.getName() + "'"))
                        .forEach(constant -> unreached.put(name(constant), "no code uses it, so nothing ever has it")));
        chosen("UnusedCodeTests.statusesAreReached", halfWired("not declare statuses nothing uses", unreached)
                .because("a filter, a count or a screen for it is always empty. Set it where that state begins, or "
                        + "delete it. If you can't tell what was meant, ask the user")
                .allowEmptyShould(true))
                .check(MAIN);
    }
}
