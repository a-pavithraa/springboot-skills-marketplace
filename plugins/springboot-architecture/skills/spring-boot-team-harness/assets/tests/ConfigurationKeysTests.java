package {{TEST_PACKAGE}};

import static org.assertj.core.api.Assertions.assertThat;

import {{TEST_PACKAGE}}.RuleChoices.Problem;
import java.io.IOException;
import java.io.InputStream;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.TreeSet;
import java.util.function.Predicate;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.springframework.boot.env.PropertiesPropertySourceLoader;
import org.springframework.boot.env.PropertySourceLoader;
import org.springframework.boot.env.YamlPropertySourceLoader;
import org.springframework.core.env.EnumerablePropertySource;
import org.springframework.core.env.PropertySource;
import org.springframework.core.io.Resource;
import org.springframework.core.io.support.PathMatchingResourcePatternResolver;

/**
 * Spring Boot ignores a property key that no dependency defines, so a misspelt, renamed or removed key fails
 * silently. This test checks every spring, management, server and logging key in the application's own
 * config files against the configuration metadata of the jars on the classpath.
 */
class ConfigurationKeysTests {

    private static final List<String> CHECKED_PREFIXES = List.of("spring.", "management.", "server.", "logging.");

    private static final String EXPOSURE = "management.endpoints.web.exposure.include";

    private static final Set<String> UNSAFE_ENDPOINTS =
            Set.of("*", "env", "configprops", "beans", "heapdump", "threaddump", "logfile", "loggers", "shutdown");

    private static final Set<String> LOCAL_PROFILES = Set.of("local", "dev", "test", "observability");

    private static final Pattern PLACEHOLDER_DEFAULT = Pattern.compile("\\$\\{([^:${}]+):([^${}]*)}");

    private static final Set<String> STAND_IN_DEFAULTS = Set.of("mock", "fake", "stub", "noop", "dummy", "changeme");

    private static final String[] METADATA_FILES = {
        "META-INF/spring-configuration-metadata.json", "META-INF/additional-spring-configuration-metadata.json"
    };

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
                } else if (metadata.deprecations.containsKey(canonical)) {
                    problems.add(new Problem(sourceOf(file), key + "|deprecated",
                            sourceOf(file) + ": " + key + " is deprecated" + metadata.deprecations.get(canonical)));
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

    private static Set<String> exposedOnThePublicPort(Map<String, String> values) {
        Set<String> exposed = new TreeSet<>();
        if (!actuatorHasItsOwnPort(values)) {
            values.forEach((key, value) -> {
                if (key.startsWith(EXPOSURE)) {
                    Stream.of(value.split(",")).map(String::strip).filter(UNSAFE_ENDPOINTS::contains).forEach(exposed::add);
                }
            });
        }
        return exposed;
    }

    /** Only says the ports differ. Whether the port is reachable depends on the deployment, which can't be read here. */
    private static boolean actuatorHasItsOwnPort(Map<String, String> values) {
        String management = port(values.get("management.server.port"));
        String server = port(values.getOrDefault("server.port", "8080"));
        if (management == null || server == null) {
            return false;
        }
        return Set.of("0", "-1").contains(management) || !management.equals(server);
    }

    /** The literal port, or the default of a ${VAR:default} placeholder; null when the file doesn't decide it. */
    private static String port(String value) {
        if (value == null) {
            return null;
        }
        String port = value.strip().replaceAll("^\\$\\{[^:}]+:(.*)}$", "$1");
        return port.contains("${") ? null : port;
    }

    /** The file in src/ whose copy in the build's output folder the test reads, so main and test files stay apart. */
    private static Path sourceOf(Resource file) throws IOException {
        Path copy = file.getFile().toPath();
        Path project = Path.of("").toAbsolutePath();
        String path = (Objects.equals(copy.getRoot(), project.getRoot()) ? project.relativize(copy) : copy)
                .toString().replace('\\', '/');
        return Path.of(path
                .replaceFirst(
                        "(target/classes|build/resources/main|bin/main|out/production/resources)/", "src/main/resources/")
                .replaceFirst(
                        "(target/test-classes|build/resources/test|bin/test|out/test/resources)/", "src/test/resources/"));
    }

    private static boolean isLocalProfile(Resource file) {
        String name = file.getFilename() == null ? "" : file.getFilename();
        int dash = name.indexOf('-');
        int dot = name.lastIndexOf('.');
        return dash > 0 && dot > dash && LOCAL_PROFILES.contains(name.substring(dash + 1, dot));
    }

    /** Whether a document of a file with several applies to local profiles only. */
    private static boolean isForLocalProfiles(PropertySource<?> document) {
        Object profiles = document.getProperty("spring.config.activate.on-profile");
        return profiles != null
                && Stream.of(profiles.toString().split("[,|]")).map(String::strip).allMatch(LOCAL_PROFILES::contains);
    }

    private static Map<String, String> valuesIn(Resource file) throws IOException {
        return valuesIn(file, document -> true);
    }

    private static Map<String, String> valuesIn(Resource file, Predicate<PropertySource<?>> counts) throws IOException {
        String name = file.getFilename() == null ? "" : file.getFilename();
        PropertySourceLoader loader =
                name.endsWith(".properties") ? new PropertiesPropertySourceLoader() : new YamlPropertySourceLoader();
        Map<String, String> values = new HashMap<>();
        for (PropertySource<?> source : loader.load(name, file)) {
            if (counts.test(source) && source instanceof EnumerablePropertySource<?> enumerable) {
                for (String key : enumerable.getPropertyNames()) {
                    values.put(key, String.valueOf(enumerable.getProperty(key)));
                }
            }
        }
        return values;
    }

    private static List<Resource> configFiles() throws IOException {
        var resolver = new PathMatchingResourcePatternResolver();
        List<Resource> files = new ArrayList<>();
        for (String pattern : List.of("application*.properties", "application*.yml", "application*.yaml")) {
            for (Resource resource : resolver.getResources("classpath*:" + pattern)) {
                if ("file".equals(resource.getURL().getProtocol())) {
                    files.add(resource);
                }
            }
        }
        return files;
    }

    private static Set<String> keysIn(Resource file) throws IOException {
        String name = file.getFilename() == null ? "" : file.getFilename();
        PropertySourceLoader loader =
                name.endsWith(".properties") ? new PropertiesPropertySourceLoader() : new YamlPropertySourceLoader();
        Set<String> keys = new HashSet<>();
        for (PropertySource<?> source : loader.load(name, file)) {
            if (source instanceof EnumerablePropertySource<?> enumerable) {
                keys.addAll(List.of(enumerable.getPropertyNames()));
            }
        }
        return keys;
    }

    /** Relaxed binding: case, dashes, underscores and list indexes don't matter. */
    private static String canonical(String key) {
        return key.replaceAll("\\[[^]]*]", "").toLowerCase().replaceAll("[-_]", "");
    }

    private record Metadata(Set<String> names, Set<String> maps, Map<String, String> deprecations) {

        static Metadata load() throws IOException {
            var metadata = new Metadata(new HashSet<>(), new HashSet<>(), new HashMap<>());
            ClassLoader classLoader = ConfigurationKeysTests.class.getClassLoader();
            for (String file : METADATA_FILES) {
                Enumeration<URL> urls = classLoader.getResources(file);
                while (urls.hasMoreElements()) {
                    try (InputStream in = urls.nextElement().openStream()) {
                        metadata.add(new String(in.readAllBytes(), StandardCharsets.UTF_8));
                    }
                }
            }
            return metadata;
        }

        @SuppressWarnings("unchecked")
        private void add(String json) {
            Map<String, Object> document = (Map<String, Object>) Objects.requireNonNull(new Json(json).value());
            for (Object item : (List<Object>) document.getOrDefault("properties", List.of())) {
                Map<String, Object> property = (Map<String, Object>) item;
                String name = canonical(String.valueOf(property.get("name")));
                names.add(name);
                if (isMap(property.get("type"))) {
                    maps.add(name);
                }
                if (property.get("deprecation") instanceof Map<?, ?> deprecation) {
                    Object replacement = deprecation.get("replacement");
                    deprecations.put(name, replacement == null ? "" : ", use " + replacement);
                } else if (Boolean.TRUE.equals(property.get("deprecated"))) {
                    deprecations.put(name, "");
                }
            }
            for (Object item : (List<Object>) document.getOrDefault("groups", List.of())) {
                Map<String, Object> group = (Map<String, Object>) item;
                if (isMap(group.get("type"))) {
                    maps.add(canonical(String.valueOf(group.get("name"))));
                }
            }
        }

        /** Each entry of a Map or a Properties, such as a JDBC driver's options, is a key of its own. */
        private static boolean isMap(Object type) {
            String name = String.valueOf(type);
            return name.startsWith("java.util.Map") || name.equals("java.util.Properties");
        }

        boolean isKnown(String canonical) {
            return names.contains(canonical) || maps.stream().anyMatch(map -> canonical.startsWith(map + "."));
        }
    }

    /**
     * Reads the metadata JSON without a JSON library. Boot's JsonParserFactory falls back to a parser that
     * returns nested objects as strings when neither Jackson nor Gson is on the test classpath.
     */
    private static final class Json {
        private final String text;
        private int at;

        Json(String text) {
            this.text = text;
        }

        Object value() {
            skipSpace();
            char c = text.charAt(at);
            if (c == '{') {
                Map<String, Object> object = new HashMap<>();
                at++;
                while (next() != '}') {
                    String key = string();
                    expect(':');
                    object.put(key, value());
                    if (next() == ',') at++;
                }
                at++;
                return object;
            }
            if (c == '[') {
                List<Object> array = new ArrayList<>();
                at++;
                while (next() != ']') {
                    array.add(value());
                    if (next() == ',') at++;
                }
                at++;
                return array;
            }
            if (c == '"') return string();
            int start = at;
            while (at < text.length() && ",}] \t\r\n".indexOf(text.charAt(at)) < 0) at++;
            String word = text.substring(start, at);
            return switch (word) {
                case "true" -> Boolean.TRUE;
                case "false" -> Boolean.FALSE;
                case "null" -> null;
                default -> word;
            };
        }

        private String string() {
            expect('"');
            StringBuilder out = new StringBuilder();
            while (text.charAt(at) != '"') {
                char c = text.charAt(at++);
                if (c != '\\') {
                    out.append(c);
                    continue;
                }
                char escaped = text.charAt(at++);
                switch (escaped) {
                    case 'n' -> out.append('\n');
                    case 't' -> out.append('\t');
                    case 'r' -> out.append('\r');
                    case 'b' -> out.append('\b');
                    case 'f' -> out.append('\f');
                    case 'u' -> {
                        out.append((char) Integer.parseInt(text.substring(at, at + 4), 16));
                        at += 4;
                    }
                    default -> out.append(escaped);
                }
            }
            at++;
            return out.toString();
        }

        private char next() {
            skipSpace();
            return text.charAt(at);
        }

        private void expect(char c) {
            if (next() != c) {
                throw new IllegalStateException("Expected '" + c + "' at offset " + at + " of configuration metadata");
            }
            at++;
        }

        private void skipSpace() {
            while (at < text.length() && Character.isWhitespace(text.charAt(at))) at++;
        }
    }
}
