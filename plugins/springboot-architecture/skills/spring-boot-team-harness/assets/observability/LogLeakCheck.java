package {{TEST_PACKAGE}};

import static org.assertj.core.api.Assertions.fail;

import ch.qos.logback.classic.Level;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.LoggerContext;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.classic.spi.IThrowableProxy;
import ch.qos.logback.classic.spi.LoggerContextListener;
import ch.qos.logback.core.AppenderBase;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.TreeSet;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Pattern;
import java.util.stream.Collectors;
import org.junit.jupiter.api.extension.AfterEachCallback;
import org.junit.jupiter.api.extension.BeforeEachCallback;
import org.junit.jupiter.api.extension.ExtensionContext;
import org.slf4j.LoggerFactory;

/**
 * Runs around every test and fails it when the app's own code logs an email address or a credential. Names, phone
 * numbers and other identifiers have no reliable shape, so REVIEW.md covers those. Framework logs are left out.
 *
 * <p>One appender watches the whole run. A leaking line is kept with the thread that logged it and the tests running
 * at that moment: the test on that thread, or, from a thread that runs no test (request handlers, executors,
 * listeners), every test running then. A test fails at its end for a leak only it was running for; a leak logged while
 * several tests ran side by side, or while none ran, fails the run once all tests finish, naming them. A leak is a
 * finding whoever logged it, so naming two or three tests is enough to find it.
 */
@SuppressWarnings("NullAway")
public class LogLeakCheck implements BeforeEachCallback, AfterEachCallback {

    private static final String BASE_PACKAGE = "{{BASE_PACKAGE}}";

    private static final ExtensionContext.Namespace NAMESPACE = ExtensionContext.Namespace.create(LogLeakCheck.class);

    /** Around a name or a value in JSON, with a backslash when the JSON is itself inside a string. */
    private static final String QUOTE = "\\\\?[\"']?";

    /** Not after the word page, as in nextPageToken or page_token, which says where the next page starts. */
    private static final String PAGE = "(?<!(?-i:Page|(?<![a-zA-Z])(?:page|PAGE))[_-]?)";

    /** A kind of leak, with the name under which the team can set its level in harness-rules.properties. */
    private record Kind(String rule, String name, Pattern pattern) {

        boolean in(String text) {
            return pattern.matcher(text).find();
        }
    }

    private static final List<Kind> SENSITIVE = List.of(
            new Kind("LogLeakCheck.jwt", "a JWT", Pattern.compile("eyJ[\\w-]+\\.[\\w-]+\\.[\\w-]+")),
            new Kind("LogLeakCheck.bearer-token", "a bearer token", Pattern.compile("(?i)bearer\\s+[\\w.~+/-]{8,}")),
            new Kind("LogLeakCheck.credential", "a credential", Pattern.compile("(?i)(password|passwd|secret|api[_-]?key|" + PAGE + "token)" + QUOTE + "\\s*[=:]\\s*"
                    + QUOTE + "(?!null\\b)[^\\s,{}\\[\\]\"']+")),
            new Kind("LogLeakCheck.email-address", "an email address", Pattern.compile("[\\w.+-]+@[\\w-]+\\.[\\w.-]+")));

    @Override
    public void beforeEach(ExtensionContext context) {
        Watch.of(context).enter(name(context));
    }

    @Override
    public void afterEach(ExtensionContext context) {
        Watch.of(context).leave(name(context));
    }

    private static String name(ExtensionContext context) {
        return context.getRequiredTestClass().getSimpleName() + "." + context.getRequiredTestMethod().getName();
    }

    private static String text(ILoggingEvent event) {
        // null when a line has only keys and values
        StringBuilder text = new StringBuilder(String.valueOf(event.getFormattedMessage()));
        if (event.getKeyValuePairs() != null) {
            event.getKeyValuePairs().forEach(pair -> text.append(' ').append(pair.key).append('=').append(pair.value));
        }
        for (IThrowableProxy cause = event.getThrowableProxy(); cause != null; cause = cause.getCause()) {
            text.append(' ').append(cause.getMessage());
        }
        return text.toString();
    }

    /** The failure ends up in test reports, so a message that holds the value itself stays out of it. */
    private static String withoutValue(String message) {
        return SENSITIVE.stream().anyMatch(kind -> kind.in(String.valueOf(message)))
                ? "(left out: the value is joined into the message)"
                : message;
    }

    private static Logger root() {
        return logback().getLogger(org.slf4j.Logger.ROOT_LOGGER_NAME);
    }

    /** While one thread starts SLF4J, it hands the others stand-in loggers: wait for Logback's own context. */
    private static LoggerContext logback() {
        long until = System.nanoTime() + 10_000_000_000L;
        while (!(LoggerFactory.getILoggerFactory() instanceof LoggerContext)) {
            if (System.nanoTime() > until) {
                throw new IllegalStateException("Logback didn't start within 10 seconds, so LogLeakCheck can't watch");
            }
            Thread.onSpinWait();
        }
        return (LoggerContext) LoggerFactory.getILoggerFactory();
    }

    private record Leak(String message, Set<String> tests) {}

    /** Every leak, so a tolerated one can't hide another; a line logged in a loop is named once. */
    private static String messages(List<Leak> leaks) {
        return leaks.stream().map(Leak::message).distinct().collect(Collectors.joining("\n"));
    }

    /** The run's one appender, kept in the root store so JUnit closes it, and with it the run, after the last test. */
    private static final class Watch extends AppenderBase<ILoggingEvent> implements LoggerContextListener, AutoCloseable {

        private final Map<Thread, String> running = new ConcurrentHashMap<>();

        private final List<Leak> leaks = Collections.synchronizedList(new ArrayList<>());

        /** What the team set to warn, by rule: printed once, after the last test. */
        private final Map<String, Set<String>> tolerated = new TreeMap<>();

        /** JUnit 6 deprecates getOrComputeIfAbsent, but its successor is missing from the JUnit 5 that Boot 3 brings. */
        @SuppressWarnings("deprecation")
        static Watch of(ExtensionContext context) {
            return context.getRoot().getStore(NAMESPACE).getOrComputeIfAbsent(Watch.class, type -> {
                Watch watch = new Watch();
                LoggerContext logback = logback();
                watch.setContext(logback);
                logback.addListener(watch);
                watch.attach();
                return watch;
            }, Watch.class);
        }

        void enter(String test) {
            attach();
            running.put(Thread.currentThread(), test);
        }

        void leave(String test) {
            running.remove(Thread.currentThread());
            List<Leak> mine = new ArrayList<>();
            synchronized (leaks) {
                leaks.removeIf(leak -> leak.tests().equals(Set.of(test)) && mine.add(leak));
            }
            if (!mine.isEmpty()) {
                fail(messages(mine));
            }
        }

        /** Boot resets Logback when a context starts, which stops and detaches every appender, this one too. */
        private void attach() {
            if (!isStarted()) {
                start();
            }
            if (!root().isAttached(this)) {
                root().addAppender(this);
            }
        }

        @Override
        protected void append(ILoggingEvent event) {
            if (!event.getLoggerName().startsWith(BASE_PACKAGE)) {
                return;
            }
            String text = text(event);
            Map<Boolean, List<Kind>> found = SENSITIVE.stream()
                    .filter(kind -> kind.in(text))
                    .collect(Collectors.partitioningBy(kind -> RuleChoices.warns(kind.rule())));
            synchronized (tolerated) {
                found.get(true).forEach(kind -> tolerated.computeIfAbsent(kind.rule(), rule -> new TreeSet<>())
                        .add(event.getLoggerName() + " logged " + kind.name() + ": " + withoutValue(event.getMessage())));
            }
            String kinds = found.get(false).stream().map(Kind::name).sorted().collect(Collectors.joining(" and "));
            if (kinds.isEmpty()) {
                return;
            }
            String own = running.get(Thread.currentThread());
            Set<String> tests = own != null ? Set.of(own) : Set.copyOf(running.values());
            leaks.add(new Leak(String.format("%s logged %s on thread %s while %s ran. Log an internal id instead, or "
                    + "give the type a toString that leaves the value out. Logs are exported as they are: %s",
                    event.getLoggerName(), kinds, event.getThreadName(),
                    tests.isEmpty() ? "no test" : String.join(", ", new TreeSet<>(tests)),
                    withoutValue(event.getMessage())), tests));
        }

        @Override
        public boolean isResetResistant() {
            return true;
        }

        @Override
        public void onReset(LoggerContext context) {
            attach();
        }

        @Override
        public void onStart(LoggerContext context) {}

        @Override
        public void onStop(LoggerContext context) {}

        @Override
        public void onLevelChange(Logger logger, Level level) {}

        @Override
        public void close() {
            logback().removeListener(this);
            root().detachAppender(this);
            stop();
            synchronized (tolerated) {
                // Also a kind that found nothing, which clears what an earlier run reported.
                SENSITIVE.stream().map(Kind::rule).filter(RuleChoices::warns)
                        .forEach(rule -> RuleChoices.warn(rule, tolerated.getOrDefault(rule, Set.of())));
            }
            synchronized (leaks) {
                if (!leaks.isEmpty()) {
                    fail(messages(leaks));
                }
            }
        }
    }
}
