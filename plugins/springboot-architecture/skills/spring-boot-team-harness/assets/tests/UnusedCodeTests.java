package {{TEST_PACKAGE}};

import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.classes;
import static {{TEST_PACKAGE}}.RuleChoices.chosen;

import com.tngtech.archunit.base.DescribedPredicate;
import com.tngtech.archunit.core.domain.JavaAccess;
import com.tngtech.archunit.core.domain.JavaAnnotation;
import com.tngtech.archunit.core.domain.JavaClass;
import com.tngtech.archunit.core.domain.JavaClasses;
import com.tngtech.archunit.core.domain.JavaField;
import com.tngtech.archunit.core.domain.JavaFieldAccess;
import com.tngtech.archunit.core.domain.JavaMethod;
import com.tngtech.archunit.core.domain.JavaModifier;
import com.tngtech.archunit.core.domain.JavaParameter;
import com.tngtech.archunit.core.domain.JavaType;
import com.tngtech.archunit.lang.ArchCondition;
import com.tngtech.archunit.lang.ArchRule;
import com.tngtech.archunit.lang.ConditionEvents;
import com.tngtech.archunit.lang.SimpleConditionEvent;
import com.tngtech.archunit.lang.syntax.elements.ClassesShouldConjunction;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.MalformedInputException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.Collection;
import java.util.Deque;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.function.Predicate;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/**
 * Code that is there and does nothing. Production methods that only tests call: dead code its tests keep alive, or an
 * internal opened up so a test can look inside. And features wired up halfway, which compile, pass their tests and look
 * finished: a setting nothing reads, a column nothing fills, a flag nothing checks, a status nothing sets. Not part
 * of the end-of-turn hook, because a service is often written and tested before anything calls it; by verify, before the pull request, everything the change added has a caller or goes. On a codebase
 * that baseline.py recorded, today's cases in src/test/resources/archunit_store are tolerated. If the record predates
 * this rule, every case fails until baseline.py runs again.
 */
class UnusedCodeTests {

    private static final JavaClasses MAIN = HarnessSupport.main();

    /** Main and test code together, so a method's callers include the tests. */
    private static final JavaClasses ALL = HarnessSupport.all();

    private static final Set<String> PRODUCTION =
            MAIN.stream().map(JavaClass::getName).collect(Collectors.toSet());

    /** Spring calls these itself, so they have no callers in the code. */
    private static final List<String> ENTRY_POINTS = List.of(
            "org.springframework.web.bind.annotation.RequestMapping",
            "org.springframework.web.bind.annotation.ExceptionHandler",
            "org.springframework.context.annotation.Bean",
            "org.springframework.context.event.EventListener",
            "org.springframework.scheduling.annotation.Scheduled",
            "org.springframework.kafka.annotation.KafkaListener",
            "org.springframework.amqp.rabbit.annotation.RabbitListener",
            "org.springframework.jms.annotation.JmsListener");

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
                .because("every reader and every screen shows a value no one can change. Add the write path, or delete "
                        + "the column and what reads it. When another system writes it, say so in the mapping: "
                        + "@Column(insertable = false, updatable = false), or @Immutable on the entity. If you can't "
                        + "tell what was meant, ask the user")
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
                        .filter(constant -> constant.getAccessesToSelf().stream().allMatch(UnusedCodeTests::isPlumbing))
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

    /**
     * A method counts when every caller is a test. Getters and setters are left out because Jackson, JPA, templates
     * and form binding call them by reflection, and so are methods named in @PreAuthorize-style expressions, which
     * bytecode can't see.
     */
    private static ArchCondition<JavaClass> notHaveMethodsOnlyTestsCall() {
        String expressions = MAIN.stream()
                .flatMap(type -> Stream.concat(Stream.of(type), type.getMethods().stream()))
                .flatMap(element -> element.getAnnotations().stream())
                .filter(annotation -> annotation.getRawType().getPackageName()
                        .equals("org.springframework.security.access.prepost"))
                .map(annotation -> String.valueOf(annotation.get("value").orElse("")))
                .collect(Collectors.joining(" "));
        return new ArchCondition<>("not have methods that only tests call") {
            @Override
            public void check(JavaClass type, ConditionEvents events) {
                if (type.isRecord() || type.isEnum() || type.isInterface() || type.isAnnotation()) {
                    return;
                }
                for (JavaMethod method : type.getMethods()) {
                    Set<JavaModifier> modifiers = method.getModifiers();
                    if (modifiers.contains(JavaModifier.PRIVATE)
                            || modifiers.contains(JavaModifier.PROTECTED)
                            || modifiers.contains(JavaModifier.SYNTHETIC)
                            || method.getName().equals("main")
                            || (method.getName().matches("(get|is)[A-Z].*") && method.getRawParameterTypes().isEmpty())
                            || (method.getName().matches("set[A-Z].*") && method.getRawParameterTypes().size() == 1)
                            || ENTRY_POINTS.stream().anyMatch(method::isMetaAnnotatedWith)
                            || overridesAnother(type, method)
                            || method.isAnnotatedWith("lombok.Generated")
                            || ofABuilder(type, method)
                            || expressions.contains("." + method.getName() + "(")) {
                        continue;
                    }
                    Set<String> callers = method.getAccessesToSelf().stream()
                            .map(access -> access.getOriginOwner().getName())
                            .collect(Collectors.toSet());
                    if (!callers.isEmpty() && callers.stream().noneMatch(PRODUCTION::contains)) {
                        events.add(SimpleConditionEvent.violated(
                                method, method.getDescription() + " is called only from tests"));
                    }
                }
            }
        };
    }

    private static final String CONFIGURATION_PROPERTIES =
            "org.springframework.boot.context.properties.ConfigurationProperties";

    /** Hibernate, Spring Data or the database fills these. */
    private static final Set<String> FILLED_BY_THE_MAPPING = Set.of("Id", "EmbeddedId", "Version", "GeneratedValue",
            "Generated", "CreationTimestamp", "UpdateTimestamp", "CurrentTimestamp", "CreatedDate", "LastModifiedDate",
            "CreatedBy", "LastModifiedBy", "TenantId", "Formula", "Transient", "Embedded", "OneToMany", "ManyToMany",
            "ElementCollection");

    private static final Set<String> OBJECT_METHODS = Set.of("equals", "hashCode", "toString", "canEqual");

    private static final Pattern STRING = Pattern.compile("\"\"\"[\\s\\S]*?\"\"\"|\"(?:[^\"\\\\\\n]|\\\\.)*\"");

    private static final Pattern SEED = Pattern.compile("(?i)\\b(?:insert\\s+into|update|merge\\s+into|copy)\\b[^;]*");

    /** The string literals of main code, where a query or an annotation names what bytecode doesn't show. */
    private static final String QUERIES = files("src/main/java", ".java")
            .filter(source -> !source.contains("@Entity"))
            .flatMap(UnusedCodeTests::strings)
            .collect(Collectors.joining("\n"));

    /** The strings of the files that write rows with a query. A statement can be split over several strings. */
    private static final String WRITES = files("src/main/java", ".java")
            .filter(source -> !source.contains("@Entity"))
            .filter(source -> strings(source).anyMatch(text -> SEED.matcher(text).find()))
            .flatMap(UnusedCodeTests::strings)
            .collect(Collectors.joining("\n"));

    private static final String RESOURCES =
            Stream.of(".yml", ".yaml", ".properties", ".xml").flatMap(suffix -> files("src/main/resources", suffix))
                    .collect(Collectors.joining("\n"));

    private static final String TEMPLATES = Stream.of(".html", ".ftlh", ".mustache", ".jte")
            .flatMap(suffix -> files("src/main/resources", suffix))
            .collect(Collectors.joining("\n"));

    /** The statements in SQL files that fill rows, such as reference data in a migration. */
    private static final String SEEDS = files("src/main/resources", ".sql")
            .map(script -> script.replaceAll("--.*", ""))
            .flatMap(script -> SEED.matcher(script).results().map(statement -> statement.group()))
            .collect(Collectors.joining("\n"));

    private static final Set<String> PARSED = parsedTypes();

    private static ClassesShouldConjunction halfWired(String rule, Map<String, String> found) {
        return classes()
                .that(DescribedPredicate.describe("are production classes", HarnessSupport.HANDWRITTEN))
                .should(new ArchCondition<JavaClass>(rule) {
                    @Override
                    public void check(JavaClass type, ConditionEvents events) {
                        for (JavaField field : type.getFields()) {
                            if (found.containsKey(name(field))) {
                                events.add(SimpleConditionEvent.violated(
                                        field, "Field <" + name(field) + ">: " + found.get(name(field))));
                            }
                        }
                    }
                });
    }

    private static String name(JavaField field) {
        return field.getOwner().getName() + "." + field.getName();
    }

    private static List<JavaField> columns() {
        return MAIN.stream()
                .filter(type -> type.isAnnotatedWith("jakarta.persistence.Entity"))
                .filter(type -> !type.isAnnotatedWith("org.hibernate.annotations.Immutable")
                        && !PARSED.contains(type.getName()))
                .flatMap(type -> type.getFields().stream())
                .filter(field -> !field.getModifiers().contains(JavaModifier.STATIC)
                        && !field.getModifiers().contains(JavaModifier.TRANSIENT)
                        && field.getAnnotations().stream()
                                .noneMatch(annotation -> FILLED_BY_THE_MAPPING.contains(annotation.getRawType().getSimpleName())
                                        || !annotation.get("mappedBy").orElse("").equals("")))
                .toList();
    }

    /** Reference data in a migration, a bulk update, a read-only mapping, or a copy of a whole object. */
    private static boolean filledElsewhere(JavaField field) {
        return inText(field, SEEDS) || inText(field, WRITES) || writtenByAnotherSystem(field) || generated(field)
                || field.getOwner().getDirectDependenciesToSelf().stream()
                        .flatMap(dependency -> dependency.getOriginClass().getMethodCallsFromSelf().stream())
                        .anyMatch(call -> call.getTarget().getName().equals("copyProperties"));
    }

    /** One of the set Lombok writes as a whole: the method that hands out a class's builder, its setters and its build(). */
    private static boolean ofABuilder(JavaClass type, JavaMethod method) {
        return handsOutABuilder(method) || type.getEnclosingClass()
                .filter(built -> List.of(type, built).contains(method.getRawReturnType()))
                .stream()
                .flatMap(built -> built.getMethods().stream())
                .anyMatch(other -> handsOutABuilder(other) && other.getRawReturnType().equals(type));
    }

    private static boolean handsOutABuilder(JavaMethod method) {
        JavaClass builder = method.getRawReturnType();
        return method.getRawParameterTypes().isEmpty() && builder.getSimpleName().endsWith("Builder")
                && builder.getEnclosingClass().filter(method.getOwner()::equals).isPresent();
    }

    private static boolean writtenByAnotherSystem(JavaField field) {
        return field.getAnnotations().stream()
                .anyMatch(annotation -> Boolean.FALSE.equals(annotation.get("insertable").orElse(true)));
    }

    /** An initializer that computes the value, such as UUID.randomUUID(), which compiles into every constructor. */
    private static boolean generated(JavaField field) {
        return field.getAccessesToSelf().stream()
                .filter(access -> access.getAccessType() == JavaFieldAccess.AccessType.SET
                        && access.getOrigin().isConstructor())
                .flatMap(access -> access.getOrigin().getMethodCallsFromSelf().stream())
                .anyMatch(call -> call.getTarget().getRawReturnType().equals(field.getRawType()));
    }

    /** In a string of main code or a method name Spring Data makes a query from. */
    private static boolean named(JavaField field, String text) {
        String property = capitalized(field.getName());
        return inText(field, text)
                || MAIN.stream().filter(JavaClass::isInterface).flatMap(type -> type.getMethods().stream())
                        .anyMatch(query -> query.getName().contains("By") && query.getName().contains(property));
    }

    private static boolean inText(JavaField field, String text) {
        String column = field.getAnnotations().stream()
                .filter(annotation -> annotation.getRawType().getSimpleName().endsWith("Column"))
                .map(annotation -> String.valueOf(annotation.get("name").orElse("")))
                .filter(name -> !name.isEmpty())
                .findFirst()
                .orElse(separated(field.getName(), "_"));
        return containsWord(text, column) || Pattern.compile("\\." + Pattern.quote(field.getName()) + "\\b").matcher(text).find();
    }

    private static Set<String> readers(JavaField field) {
        return users(field, method -> isGetter(field, method), JavaFieldAccess.AccessType.GET);
    }

    private static Set<String> writers(JavaField field) {
        return users(field, method -> isSetter(field, method), JavaFieldAccess.AccessType.SET);
    }

    /**
     * Every reader copies the flag into a response of the same property, whose accessor no production code calls, or
     * into a new row of the same entity.
     */
    private static boolean onlyShown(JavaField field) {
        if (readThroughAProjection(field)) {
            return false;
        }
        Set<JavaClass> responses = new HashSet<>();
        for (JavaMethod getter : field.getOwner().getMethods()) {
            if (!isGetter(field, getter)) {
                continue;
            }
            if (overridesAnother(field.getOwner(), getter)) {
                return false;
            }
            for (JavaAccess<?> access : getter.getAccessesToSelf()) {
                boolean clones = access.getOrigin().getConstructorCallsFromSelf().stream()
                        .anyMatch(call -> call.getTargetOwner().equals(field.getOwner()));
                if (clones || fromObjectMethod(field.getOwner(), access)) {
                    continue;
                }
                // Read more often than it is copied: the method also checks it.
                long reads = getter.getAccessesToSelf().stream()
                        .filter(other -> other.getOrigin().equals(access.getOrigin()))
                        .count();
                Set<JavaClass> built = access.getOrigin().getConstructorCallsFromSelf().stream()
                        .map(call -> call.getTargetOwner())
                        .filter(type -> type.isRecord() && type.tryGetField(field.getName()).isPresent())
                        .collect(Collectors.toSet());
                if (built.isEmpty() || reads > access.getOrigin().getConstructorCallsFromSelf().stream()
                        .filter(call -> built.contains(call.getTargetOwner())).count()) {
                    return false;
                }
                responses.addAll(built);
            }
        }
        if (responses.isEmpty()) {
            return readers(field).isEmpty();
        }
        return direct(field, method -> isGetter(field, method), JavaFieldAccess.AccessType.GET).isEmpty()
                && responses.stream().allMatch(type -> type.tryGetMethod(field.getName())
                        .map(accessor -> accessor.getAccessesToSelf().isEmpty())
                        .orElse(false));
    }

    /** A Spring Data projection: an interface with the same getter, which Spring implements from the column. */
    private static boolean readThroughAProjection(JavaField field) {
        return MAIN.stream().filter(JavaClass::isInterface).flatMap(type -> type.getMethods().stream())
                .anyMatch(method -> isGetter(field, method) && !method.getAccessesToSelf().isEmpty());
    }

    /** Who reads or sets a field, through its accessor or directly. An accessor an interface declares counts as used. */
    private static Set<String> users(JavaField field, Predicate<JavaMethod> accessor, JavaFieldAccess.AccessType kind) {
        JavaClass owner = field.getOwner();
        Set<String> users = new HashSet<>();
        for (JavaMethod method : owner.getMethods()) {
            if (accessor.test(method)) {
                method.getAccessesToSelf().stream().filter(access -> !fromObjectMethod(owner, access))
                        .forEach(access -> users.add(access.getOriginOwner().getName()));
                if (overridesAnother(owner, method)) {
                    users.add(owner.getName());
                }
            }
        }
        users.addAll(direct(field, accessor, kind));
        return users;
    }

    private static Set<String> direct(JavaField field, Predicate<JavaMethod> accessor, JavaFieldAccess.AccessType kind) {
        JavaClass owner = field.getOwner();
        Set<String> users = new HashSet<>();
        for (JavaFieldAccess access : field.getAccessesToSelf()) {
            boolean own = access.getOriginOwner().equals(owner);
            boolean plumbing = own && (fromObjectMethod(owner, access)
                    || owner.getMethods().stream().anyMatch(method -> method.equals(access.getOrigin()) && accessor.test(method))
                    || access.getOrigin().isConstructor() && access.getOrigin().getRawParameterTypes().isEmpty());
            if (access.getAccessType() == kind && !plumbing) {
                users.add(access.getOriginOwner().getName());
            }
        }
        return users;
    }

    private static boolean fromObjectMethod(JavaClass owner, JavaAccess<?> access) {
        return access.getOriginOwner().equals(owner) && OBJECT_METHODS.contains(access.getOrigin().getName());
    }

    private static boolean isGetter(JavaField field, JavaMethod method) {
        String property = capitalized(field.getName());
        return method.getRawParameterTypes().isEmpty()
                && Set.of("get" + property, "is" + property, field.getName()).contains(method.getName());
    }

    private static boolean isSetter(JavaField field, JavaMethod method) {
        String property = capitalized(field.getName());
        return method.getRawParameterTypes().size() == 1
                && (method.getName().equals("set" + property)
                        || method.getName().equals("set" + property.replaceFirst("^Is(?=[A-Z])", "")));
    }

    /**
     * Adds a setting when no code calls its accessor, no template reads it, and no annotation, placeholder or config
     * file names its key. The accessors, such as ".desk.openingHours", lead to it from the bean a template names; a
     * single one, such as ".url", counts only after a name for settings, since any object can have a url.
     */
    private static void collectUnread(
            JavaClass type, String path, String accessors, Map<String, String> unread, Set<String> visited) {
        if (!PRODUCTION.contains(type.getName()) || !visited.add(type.getName())) {
            return;
        }
        for (JavaField field : type.getFields()) {
            if (field.getModifiers().contains(JavaModifier.STATIC)) {
                continue;
            }
            String key = path + "." + separated(field.getName(), "-");
            String accessor = accessors + "\\.(?:get|is)?" + field.getName() + "\\b(?:\\(\\))?";
            if (readers(field).isEmpty() && !namesKey(key)
                    && !Pattern.compile("(?i)" + (accessors.isEmpty() ? settingsName(type) : "") + accessor)
                            .matcher(TEMPLATES).find()) {
                // Two settings can share a type: the first key by name is reported, so the recorded text stays the same.
                unread.merge(name(field), key + " is bound and nothing reads it",
                        (one, other) -> one.compareTo(other) <= 0 ? one : other);
                continue;
            }
            field.getAllInvolvedRawTypes().stream()
                    .filter(nested -> !nested.isEnum())
                    .forEach(nested -> collectUnread(nested, key, accessor, unread, visited));
        }
        visited.remove(type.getName());
    }

    private static String settingsName(JavaClass type) {
        // SupportSettings is ${@supportSettings}, or ${support} where a controller put it in the model under that name.
        String words = type.getSimpleName().replaceAll("(?<=[a-z0-9])(?=[A-Z])", "|");
        return "(?:" + type.getSimpleName() + "|\\b(?:" + words + ")|propert(?:y|ies)|props|settings?|config(?:uration)?|options)(?:\\(\\))?";
    }

    private static boolean namesKey(String key) {
        if (QUERIES.contains(key) || TEMPLATES.contains(key) || RESOURCES.contains("${" + key)) {
            return true;
        }
        return MAIN.stream()
                .flatMap(type -> Stream.concat(Stream.of(type), type.getMethods().stream()))
                .flatMap(element -> element.getAnnotations().stream())
                .filter(annotation -> annotation.getRawType().getSimpleName().matches("ConditionalOn(Boolean)?Property"))
                .anyMatch(annotation -> Stream.of("name", "value")
                        .flatMap(attribute -> Stream.of((String[]) annotation.get(attribute).orElse(new String[0])))
                        .anyMatch(name -> (prefix(annotation) + "." + name).equals(key)));
    }

    private static String prefix(JavaAnnotation<?> annotation) {
        String prefix = String.valueOf(annotation.get("prefix").orElse(""));
        return prefix.isEmpty() && annotation.getRawType().getName().equals(CONFIGURATION_PROPERTIES)
                ? String.valueOf(annotation.get("value").orElse("")) : prefix;
    }

    /**
     * Types whose values come from outside: a parameter of a controller or listener, a type named by its class object,
     * which JSON mappers and enum parsers take, and whatever those hold.
     */
    private static Set<String> parsedTypes() {
        Deque<JavaClass> open = new ArrayDeque<>();
        for (JavaClass type : MAIN) {
            boolean controller = type.isMetaAnnotatedWith("org.springframework.stereotype.Controller");
            type.getMethods().stream()
                    // A status a GET takes only filters: no row gets it that way.
                    .filter(method -> controller
                            && !method.isAnnotatedWith("org.springframework.web.bind.annotation.GetMapping")
                            || method.getAnnotations().stream()
                            .anyMatch(annotation -> annotation.getRawType().getSimpleName().endsWith("Listener")))
                    .flatMap(method -> method.getParameters().stream())
                    .map(JavaParameter::getType)
                    .map(JavaType::getAllInvolvedRawTypes)
                    .forEach(open::addAll);
            type.getReferencedClassObjects().stream()
                    .filter(reference -> !reference.getOwner().getOwner().equals(reference.getRawType()))
                    // EntityManager.find(Ticket.class, id) loads a row; it brings in no value.
                    .filter(reference -> !(reference.getRawType().isAnnotatedWith("jakarta.persistence.Entity")
                            && reference.getOwner().getMethodCallsFromSelf().stream().anyMatch(call ->
                                    call.getTargetOwner().getPackageName().startsWith("jakarta.persistence"))))
                    .forEach(reference -> open.add(reference.getRawType()));
            type.getSuperclass().filter(parent -> parent.toErasure().getSimpleName().endsWith("TypeReference"))
                    .ifPresent(parent -> open.addAll(parent.getAllInvolvedRawTypes()));
            type.getMethods().stream()
                    .filter(method -> type.isEnum() && Set.of("values", "valueOf").contains(method.getName()))
                    .filter(method -> !method.getAccessesToSelf().stream().allMatch(UnusedCodeTests::isPlumbing))
                    .forEach(method -> open.add(type));
        }
        Set<String> parsed = new HashSet<>();
        while (!open.isEmpty()) {
            JavaClass type = open.pop();
            if (PRODUCTION.contains(type.getName()) && parsed.add(type.getName())) {
                type.getFields().forEach(field -> open.addAll(field.getAllInvolvedRawTypes()));
            }
        }
        return parsed;
    }

    /** An enum's own initializer, and the class javac adds for a switch over it. */
    private static boolean isPlumbing(JavaAccess<?> access) {
        JavaClass origin = access.getOriginOwner();
        return access.getOrigin().getName().equals("<clinit>")
                        && (origin.equals(access.getTargetOwner()) || origin.getName().matches(".*\\$\\d+"))
                || origin.equals(access.getTargetOwner()) && access.getOrigin().getName().equals("$values");
    }

    private static boolean containsWord(String text, String word) {
        return Pattern.compile("\\b" + Pattern.quote(word) + "\\b", Pattern.CASE_INSENSITIVE).matcher(text).find();
    }

    private static String capitalized(String name) {
        return Character.toUpperCase(name.charAt(0)) + name.substring(1);
    }

    private static String separated(String name, String separator) {
        return name.replaceAll("([a-z0-9])([A-Z])", "$1" + separator + "$2").toLowerCase(Locale.ROOT);
    }

    private static Stream<String> strings(String source) {
        return STRING.matcher(source).results().map(literal -> literal.group());
    }

    private static Stream<String> files(String folder, String suffix) {
        Path root = Path.of(folder);
        if (!Files.isDirectory(root)) {
            return Stream.empty();
        }
        try (Stream<Path> paths = Files.walk(root)) {
            return paths.filter(path -> path.toString().endsWith(suffix)).map(UnusedCodeTests::read).toList().stream();
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    private static String read(Path path) {
        try {
            try {
                return Files.readString(path);
            } catch (MalformedInputException e) {
                return Files.readString(path, StandardCharsets.ISO_8859_1);
            }
        } catch (IOException e) {
            throw new UncheckedIOException("Cannot read " + path, e);
        }
    }

    private static boolean overridesAnother(JavaClass type, JavaMethod method) {
        return Stream.concat(type.getAllRawSuperclasses().stream(), type.getAllRawInterfaces().stream())
                .flatMap(other -> other.getMethods().stream())
                .anyMatch(other -> other.getName().equals(method.getName())
                        && other.getRawParameterTypes().size() == method.getRawParameterTypes().size());
    }
}
