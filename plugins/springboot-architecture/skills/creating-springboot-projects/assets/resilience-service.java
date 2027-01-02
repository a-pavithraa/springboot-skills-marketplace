package {{PACKAGE}}.{{MODULE}}.service;

import {{PACKAGE}}.{{MODULE}}.client.{{NAME}}DTO;
import {{PACKAGE}}.shared.DependencyUnavailableException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.resilience.annotation.ConcurrencyLimit;
import org.springframework.resilience.annotation.Retryable;
import org.springframework.stereotype.Service;

import java.util.Optional;

/**
 * Native resiliency features in Spring Framework 7:
 * - @Retryable - Automatic retry support (org.springframework.resilience.annotation)
 * - @ConcurrencyLimit - Concurrency control and rate limiting
 *
 * Requires @EnableResilientMethods on @Configuration class (below).
 * {{NAME}}IntegrationService and {{NAME}}DTO come with http-service-client.java, DependencyUnavailableException with
 * exception-handler.java.
 * Circuit breaker requires Resilience4j (NOT native).
 *
 * Primary references (official):
 *   https://spring.io/blog/2025/09/09/core-spring-resilience-features/
 *   https://docs.spring.io/spring-framework/reference/core/resilience.html
 */
@Service
public class {{NAME}}Service {
    private static final Logger LOG = LoggerFactory.getLogger({{NAME}}Service.class);
    private final {{NAME}}IntegrationService integration;

    public {{NAME}}Service({{NAME}}IntegrationService integration) {
        this.integration = integration;
    }

    // 1 initial attempt + maxRetries — up to 4 total invocations.
    // Name the exception that can pass: a bare @Retryable, like RuntimeException.class, also repeats a 404 or a 400.
    // This is a read. Retry a write only when repeating it is safe, such as with a key by which the other service drops
    // the second request: after a timeout, the first one may have been carried out.
    @Retryable(
            includes = {DependencyUnavailableException.class},
            maxRetries = 3,
            delay = 1000,
            multiplier = 2
    )
    public Optional<{{NAME}}DTO> getById(Long id) {
        LOG.info("Fetching by id: {}", id);
        return integration.fetchById(id);
    }

    @ConcurrencyLimit(2)
    public void processSlowTask(String id) {
        LOG.info("Processing slow task for id: {}", id);
        sleep();
        LOG.info("Done for id: {}", id);
    }

    private void sleep() {
        try {
            Thread.sleep(4000);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}

// ============================================================
// SWITCH THE ANNOTATIONS ON
// ============================================================

// package {{PACKAGE}}.config;
//
// import org.springframework.context.annotation.Configuration;
// import org.springframework.resilience.annotation.EnableResilientMethods;
//
// /**
//  * Required for @Retryable and @ConcurrencyLimit. If an annotated class implements an interface, use
//  * proxyTargetClass = true: the default JDK proxy never retries there (Framework 7.0.9). Calls from inside the same
//  * class skip the proxy too; the harness's CodeRulesTests checks for them.
//  */
// @Configuration
// @EnableResilientMethods
// public class ResilienceConfig {
// }
