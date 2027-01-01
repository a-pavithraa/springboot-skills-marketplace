package {{TEST_PACKAGE}};

import jakarta.persistence.EntityManager;
import jakarta.persistence.EntityManagerFactory;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.util.ArrayList;
import java.util.List;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.support.BeanDefinitionRegistry;
import org.springframework.beans.factory.support.RootBeanDefinition;
import org.springframework.context.ConfigurableApplicationContext;
import org.springframework.core.NestedExceptionUtils;
import org.springframework.orm.jpa.EntityManagerHolder;
import org.springframework.test.context.ContextConfigurationAttributes;
import org.springframework.test.context.ContextCustomizer;
import org.springframework.test.context.ContextCustomizerFactory;
import org.springframework.test.context.MergedContextConfiguration;
import org.springframework.test.context.TestContext;
import org.springframework.test.context.TestExecutionListener;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.web.context.WebApplicationContext;
import org.springframework.web.servlet.HandlerInterceptor;
import org.springframework.web.servlet.config.annotation.InterceptorRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

/**
 * In a test that rolls back, makes each MockMvc request load its entities from the database, as a request in
 * production does. Without it all requests of a {@code @Transactional} test share the entities the first one loaded,
 * and their changes may never be written: a delete that fails for every real user passes. The test still rolls back.
 * META-INF/spring.factories registers it for every Spring test; it does nothing outside a test's transaction.
 *
 * <p>It runs no commit, so an after-commit listener and a constraint the database checks at commit still need a test
 * that commits.
 */
@SuppressWarnings("NullAway")
public class FreshEntitiesPerRequest implements ContextCustomizerFactory, TestExecutionListener {

    /** Requests that answered success with changes that can't be saved. MockMvc runs them on the test's thread. */
    private static final ThreadLocal<List<AssertionError>> UNSAVED = ThreadLocal.withInitial(ArrayList::new);

    @Override
    public ContextCustomizer createContextCustomizer(
            Class<?> testClass, List<ContextConfigurationAttributes> attributes) {
        return new AddsTheInterceptor();
    }

    @Override
    public void beforeTestMethod(TestContext context) {
        UNSAVED.remove();
    }

    @Override
    public void afterTestMethod(TestContext context) {
        List<AssertionError> unsaved = UNSAVED.get();
        UNSAVED.remove();
        if (!unsaved.isEmpty()) {
            AssertionError first = unsaved.get(0);
            unsaved.stream().skip(1).forEach(first::addSuppressed);
            throw first;
        }
    }

    /** A record, so that all tests still share one application context. */
    private record AddsTheInterceptor() implements ContextCustomizer {

        @Override
        public void customizeContext(ConfigurableApplicationContext context, MergedContextConfiguration merged) {
            if (context instanceof WebApplicationContext
                    && context.getBeanFactory() instanceof BeanDefinitionRegistry beans) {
                beans.registerBeanDefinition("freshEntitiesPerRequest", new RootBeanDefinition(Configurer.class));
            }
        }
    }

    static class Configurer implements WebMvcConfigurer {

        private final ObjectProvider<EntityManagerFactory> factories;

        Configurer(ObjectProvider<EntityManagerFactory> factories) {
            this.factories = factories;
        }

        @Override
        public void addInterceptors(InterceptorRegistry registry) {
            registry.addInterceptor(new AroundEachRequest(factories)).order(Integer.MIN_VALUE);
        }
    }

    private record AroundEachRequest(ObjectProvider<EntityManagerFactory> factories) implements HandlerInterceptor {

        @Override
        public boolean preHandle(HttpServletRequest request, HttpServletResponse response, Object handler) {
            for (EntityManager entities : ofTheTest()) {
                write(entities, "What the test prepared before " + named(request) + " can't be saved");
                entities.clear();
            }
            return true;
        }

        @Override
        public void afterCompletion(
                HttpServletRequest request, HttpServletResponse response, Object handler, Exception failure) {
            boolean refused = failure != null || response.getStatus() >= 400;
            for (EntityManager entities : ofTheTest()) {
                if (refused && rolledBack(entities)) {
                    // Production drops what this request changed, so the next one must not find it.
                    entities.clear();
                    continue;
                }
                // A refusal outside a transaction saves nothing in production, so what it left is no mistake.
                write(
                        entities,
                        refused
                                ? null
                                : named(request) + " answered " + response.getStatus()
                                        + ", but its changes can't be saved, so in production it fails");
            }
        }

        private static String named(HttpServletRequest request) {
            return request.getMethod() + " " + request.getRequestURI();
        }

        /** The entity managers of the transaction the test runs in; none when the request has its own. */
        private List<EntityManager> ofTheTest() {
            if (!TransactionSynchronizationManager.isActualTransactionActive()) {
                return List.of();
            }
            List<EntityManager> found = new ArrayList<>();
            for (EntityManagerFactory factory : factories) {
                if (TransactionSynchronizationManager.getResource(factory) instanceof EntityManagerHolder holder
                        && holder.getEntityManager().isJoinedToTransaction()) {
                    found.add(holder.getEntityManager());
                }
            }
            return found;
        }

        /** Whether a transactional method failed. The mark stays for the rest of the test. */
        private static boolean rolledBack(EntityManager entities) {
            try {
                return entities.getTransaction().getRollbackOnly();
            } catch (IllegalStateException e) {
                return false; // JTA keeps its transactions to itself.
            }
        }

        private static void write(EntityManager entities, String problem) {
            if (TransactionSynchronizationManager.isCurrentTransactionReadOnly()) {
                return;
            }
            try {
                entities.flush();
            } catch (RuntimeException e) {
                entities.clear();
                if (problem != null) {
                    UNSAVED.get()
                            .add(new AssertionError(
                                    problem + ": "
                                            + NestedExceptionUtils.getMostSpecificCause(e).getMessage()
                                            + ". The test's own transaction hid this. Fix how the code saves or"
                                            + " deletes the entity, not the test",
                                    e));
                }
            }
        }
    }
}
