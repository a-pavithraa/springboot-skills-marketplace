package {{TEST_PACKAGE}};

import static org.assertj.core.api.Assertions.assertThat;
import static {{TEST_PACKAGE}}.ConfigurationKeysSupport.*;

import java.io.IOException;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.junit.jupiter.api.Test;
import org.springframework.core.io.Resource;
import {{TEST_PACKAGE}}.RuleChoices.Problem;

/**
 * Spring Boot ignores a property key that no dependency defines, so a misspelt, renamed or removed key fails
 * silently. This test checks every spring, management, server and logging key in the application's own
 * config files against the configuration metadata of the jars on the classpath.
 */
@SuppressWarnings("NullAway")
class ConfigurationKeysTests {

    @Test
    void everyBootKeyIsDefinedAndCurrent() throws IOException {
        Metadata metadata = Metadata.load();
        List<Problem> problems = new ArrayList<>();
        for (Resource file : configFiles()) {
            for (String key : keysIn(file)) {
                if (CHECKED_PREFIXES.stream().noneMatch(key::startsWith)) {
                    continue;
                }
                String canonical = canonical(key);
                if (!metadata.isKnown(canonical)) {
                    problems.add(new Problem(sourceOf(file), key + "|undefined",
                            sourceOf(file) + ": " + key + " is defined by no dependency, so Boot ignores it"));
                } else if (metadata.deprecations().containsKey(canonical)) {
                    problems.add(new Problem(sourceOf(file), key + "|deprecated",
                            sourceOf(file) + ": " + key + " is deprecated" + metadata.deprecations().get(canonical)));
                }
            }
        }
        assertThat(RuleChoices.unrecorded("ConfigurationKeysTests.everyBootKeyIsDefinedAndCurrent", problems))
                .as("Fix or remove these configuration keys")
                .isEmpty();
    }

    @Test
    void shippedConfigKeepsActuatorPrivate() throws IOException {
        List<Problem> problems = new ArrayList<>();
        Map<String, String> base = new HashMap<>();
        for (Resource file : configFiles()) {
            if (!String.valueOf(file.getFilename()).contains("-")) {
                base.putAll(valuesIn(file));
            }
        }
        for (Resource file : configFiles()) {
            if (isLocalProfile(file)) {
                continue;
            }
            Path source = sourceOf(file);
            Map<String, String> values = valuesIn(file);
            Map<String, String> effective = new HashMap<>(base);
            effective.putAll(values);
            Set<String> exposed = exposedOnThePublicPort(effective);
            if (values.keySet().stream().noneMatch(key -> key.startsWith(EXPOSURE))) {
                // What the file only inherits is reported for the file that sets it.
                exposed.removeAll(exposedOnThePublicPort(base));
            }
            for (String endpoint : exposed) {
                problems.add(new Problem(source, "actuator " + endpoint + "|public-port",
                        source + " exposes " + endpoint + " on the public port. Move it to a local profile, or set "
                                + "management.server.port to a literal port other than server.port, "
                                + "and keep that port off the public network"));
            }
            if ("always".equals(values.get("management.endpoint.health.show-details"))) {
                problems.add(new Problem(source, "management.endpoint.health.show-details|always",
                        source + " shows health details to anyone. Use when-authorized"));
            }
        }
        assertThat(RuleChoices.unrecorded("ConfigurationKeysTests.shippedConfigKeepsActuatorPrivate", problems))
                .as("Actuator can leak secrets and internals")
                .isEmpty();
    }

    @Test
    void shippedConfigHasNoStandInDefaults() throws IOException {
        List<Problem> problems = new ArrayList<>();
        for (Resource file : configFiles()) {
            Path source = sourceOf(file);
            if (isLocalProfile(file) || source.startsWith("src/test")) {
                continue;
            }
            Map<String, String> shipped = valuesIn(file, document -> !isForLocalProfiles(document));
            shipped.forEach((key, value) -> PLACEHOLDER_DEFAULT.matcher(value).results()
                    .filter(placeholder -> STAND_IN_DEFAULTS.contains(placeholder.group(2).strip().toLowerCase()))
                    .forEach(placeholder -> problems.add(new Problem(source, key + "|stand-in",
                            source + ": " + key + " falls back to "
                                    + placeholder.group(2).strip() + " when " + placeholder.group(1) + " is unset, so a "
                                    + "deploy that forgets it runs on a stand-in. Keep the key and drop only the default: "
                                    + "without the key, a bean with matchIfMissing = true still picks the stand-in. A local "
                                    + "profile or a demo that wants the stand-in sets it by name. Where only "
                                    + "@ConfigurationProperties reads the key, an unset variable binds as the text ${"
                                    + placeholder.group(1) + "}: reject that there"))));
        }
        assertThat(RuleChoices.unrecorded("ConfigurationKeysTests.shippedConfigHasNoStandInDefaults", problems))
                .as("A shipped config file defaults to a stand-in")
                .isEmpty();
    }
}
