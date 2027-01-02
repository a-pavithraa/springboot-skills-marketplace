package {{PACKAGE}}.{{MODULE}}.client;

import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.service.annotation.GetExchange;
import org.springframework.web.service.annotation.HttpExchange;
import org.springframework.web.service.annotation.PostExchange;

import java.util.List;

/**
 * HTTP Service Client template (Spring Boot 4 simplified approach).
 *
 * Spring Boot 4 dramatically simplifies HTTP client creation:
 * - Define interface with @HttpExchange
 * - Use @GetExchange, @PostExchange, @PutExchange, @DeleteExchange
 * - Spring Boot auto-configures RestClient and creates proxy
 * - No manual HttpServiceProxyFactory setup needed!
 *
 * Benefits:
 * - Less boilerplate than RestTemplate or WebClient
 * - Type-safe API definitions
 * - Supports API versioning
 * - Built-in JSON serialization
 *
 * Call it only through {{NAME}}IntegrationService below, which turns the other service's failures into this service's
 * own exceptions.
 */
@HttpExchange
public interface {{NAME}}Client {

    /**
     * Simple GET request returning a list.
     */
    @GetExchange(url = "/api/{{MODULE}}")
    List<{{NAME}}DTO> findAll();

    /**
     * GET with path variable. Not an Optional: a 404 throws HttpClientErrorException.NotFound whatever the return type.
     * NotFoundRestClientAdapterDecorator changes that, but for every method of the group: findAll would return null.
     */
    @GetExchange(url = "/api/{{MODULE}}/{id}")
    {{NAME}}DTO findById(@PathVariable Long id);

    /**
     * GET with query parameters.
     */
    @GetExchange(url = "/api/{{MODULE}}/search")
    List<{{NAME}}DTO> search(@RequestParam("q") String query);

    /**
     * GET with API versioning (v1.0). Without the apiversion property below, the call throws IllegalStateException.
     */
    @GetExchange(url = "/api/{{MODULE}}/search", version = "1.0")
    List<{{NAME}}DTO> searchV1(@RequestParam("q") String query);

    /**
     * GET with API versioning (v2.0).
     */
    @GetExchange(url = "/api/{{MODULE}}/search", version = "2.0")
    List<{{NAME}}DTO> searchV2(@RequestParam("q") String query);

    /**
     * POST request.
     */
    @PostExchange(url = "/api/{{MODULE}}")
    {{NAME}}DTO create(@RequestBody Create{{NAME}}Request request);
}

// ============================================================
// THE OTHER SERVICE'S JSON: only the fields this service reads
// ============================================================

// package {{PACKAGE}}.{{MODULE}}.client;
//
// public record {{NAME}}DTO(Long id, String name) {}

// package {{PACKAGE}}.{{MODULE}}.client;
//
// public record Create{{NAME}}Request(String name) {}

// ============================================================
// CLIENT CONFIGURATION - Spring Boot 4 Simplified Approach
// ============================================================

// package {{PACKAGE}}.config;
//
// import org.springframework.context.annotation.Configuration;
// import org.springframework.web.service.registry.ImportHttpServices;
// import {{PACKAGE}}.{{MODULE}}.client.{{NAME}}Client;
//
// /**
//  * Spring Boot 4 HTTP Service Client configuration.
//  *
//  * Before Spring Boot 4, you had to manually create beans with
//  * HttpServiceProxyFactory and RestClientAdapter. Now it's just
//  * one annotation!
//  */
// @Configuration
// @ImportHttpServices(group = "{{name}}", types = {{NAME}}Client.class)
// public class ClientConfig {
//     // That's it! Spring Boot 4 handles the rest.
//     // Group organizes services sharing the same HTTP client config.
//     // RestClient is the default client type (use clientType for WebClient).
// }

// ============================================================
// CONFIGURING BASE URL (application.yml)
// ============================================================
//
// Spring Boot 4 property structure:
//   spring.http.clients.*                  - global defaults for every HTTP client
//   spring.http.serviceclient.<group>.*    - per-@ImportHttpServices-group config
// Group name = the `group` attribute on @ImportHttpServices (defaults to "default").
//
// spring:
//   http:
//     clients:                       # global defaults
//       connect-timeout: 5s
//       read-timeout: 10s
//     serviceclient:
//       {{name}}:                    # group name from @ImportHttpServices(group = "{{name}}")
//         base-url: http://localhost:8080
//         connect-timeout: 2s        # overrides global for this group
//         read-timeout: 10s
//         default-header:            # HttpClientProperties.defaultHeader (singular)
//           X-Client-Version: "1.0"
//         apiversion:                # how searchV1 and searchV2 send their version
//           insert:
//             header: API-Version

// ============================================================
// THE ONE CALLER: failures become this service's own
// ============================================================

// package {{PACKAGE}}.{{MODULE}}.service;
//
// import {{PACKAGE}}.{{MODULE}}.client.Create{{NAME}}Request;
// import {{PACKAGE}}.{{MODULE}}.client.{{NAME}}Client;
// import {{PACKAGE}}.{{MODULE}}.client.{{NAME}}DTO;
// import {{PACKAGE}}.shared.DependencyFailedException;
// import {{PACKAGE}}.shared.DependencyUnavailableException;
// import {{PACKAGE}}.shared.DomainException;
// import org.springframework.http.InvalidMediaTypeException;
// import org.springframework.stereotype.Service;
// import org.springframework.web.client.HttpClientErrorException;
// import org.springframework.web.client.HttpServerErrorException;
// import org.springframework.web.client.RestClientException;
// import java.io.IOException;
// import java.util.List;
// import java.util.Optional;
// import java.util.function.Supplier;
//
// /**
//  * Calls {{NAME}}Client and translates what goes wrong. The two Dependency exceptions come with exception-handler.java,
//  * which answers them with 503 and 502. A status handler on the RestClient is no place for this: it never sees a
//  * timeout or a refused connection.
//  */
// @Service
// public class {{NAME}}IntegrationService {
//     private static final String OTHER_SERVICE = "{{name}}";
//
//     private final {{NAME}}Client client;
//
//     public {{NAME}}IntegrationService({{NAME}}Client client) {
//         this.client = client;
//     }
//
//     public List<{{NAME}}DTO> fetchAll() {
//         return call(client::findAll);
//     }
//
//     public List<{{NAME}}DTO> search(String query) {
//         return call(() -> client.search(query));
//     }
//
//     public List<{{NAME}}DTO> searchV1(String query) {
//         return call(() -> client.searchV1(query));
//     }
//
//     public List<{{NAME}}DTO> searchV2(String query) {
//         return call(() -> client.searchV2(query));
//     }
//
//     /** Empty when the other service has none. Whether that is a 404 of ours is for the caller to say. */
//     public Optional<{{NAME}}DTO> fetchById(Long id) {
//         try {
//             return Optional.of(call(() -> client.findById(id)));
//         } catch (HttpClientErrorException.NotFound e) {
//             return Optional.empty();
//         }
//     }
//
//     /** A refusal that means something here becomes our own error, in our own words: never pass on e.getMessage(). */
//     public {{NAME}}DTO create(Create{{NAME}}Request request) {
//         try {
//             return call(() -> client.create(request));
//         } catch (HttpClientErrorException.Conflict e) {
//             throw new DomainException("ALREADY_EXISTS", "{{NAME}} already exists");
//         }
//     }
//
//     private static <T> T call(Supplier<T> request) {
//         T answer;
//         try {
//             answer = request.get();
//         } catch (HttpClientErrorException e) {
//             // It refused our request. Unless the caller knows what that means, it is our bug: a 500.
//             throw e;
//         } catch (HttpServerErrorException.BadGateway
//                 | HttpServerErrorException.ServiceUnavailable
//                 | HttpServerErrorException.GatewayTimeout e) {
//             throw new DependencyUnavailableException(OTHER_SERVICE, e);
//         } catch (RuntimeException e) {
//             if (noWholeAnswer(e)) {
//                 throw new DependencyUnavailableException(OTHER_SERVICE, e);
//             }
//             // A 500, unreadable JSON, or a content type that is none.
//             if (e instanceof RestClientException || e instanceof InvalidMediaTypeException) {
//                 throw new DependencyFailedException(OTHER_SERVICE, e);
//             }
//             throw e;
//         }
//         // A success without a body. A call that expects none needs a method of its own.
//         if (answer == null) {
//             throw new DependencyFailedException(OTHER_SERVICE, new IllegalStateException("The answer is empty"));
//         }
//         return answer;
//     }
//
//     /**
//      * It sent nothing, or broke off: an IOException among the causes, or Reactor Netty's timeout, which is none and can
//      * come without a RestClientException around it. By name, since Netty is there only when something brings it in, such
//      * as WebClient; Spring Boot then prefers it to the JDK's client.
//      */
//     private static boolean noWholeAnswer(Throwable e) {
//         for (Throwable cause = e; cause != null; cause = cause.getCause()) {
//             if (cause instanceof IOException
//                     || cause.getClass().getName().equals("io.netty.handler.timeout.ReadTimeoutException")) {
//                 return true;
//             }
//         }
//         return false;
//     }
// }

// ============================================================
// ADVANCED: Custom RestClient Configuration
// ============================================================

// package {{PACKAGE}}.config;
//
// import org.springframework.beans.factory.annotation.Value;
// import org.springframework.context.annotation.Bean;
// import org.springframework.context.annotation.Configuration;
// import org.springframework.web.client.RestClient;
// import org.springframework.web.client.support.RestClientAdapter;
// import org.springframework.web.service.invoker.HttpServiceProxyFactory;
// import {{PACKAGE}}.{{MODULE}}.client.{{NAME}}Client;
//
// /**
//  * Use this approach if you need custom RestClient configuration:
//  * - Custom headers (authentication)
//  * - Interceptors
//  * - Error handlers
//  * - Custom message converters
//  */
// @Configuration
// public class CustomClientConfig {
//
//     @Bean
//     RestClient {{MODULE}}RestClient(
//             RestClient.Builder builder,
//             @Value("${services.{{MODULE}}.url}") String baseUrl
//     ) {
//         return builder
//                 .baseUrl(baseUrl)
//                 .defaultHeader("X-Client-Version", "1.0")
//                 .build();
//     }
//
//     @Bean
//     {{NAME}}Client {{MODULE}}Client(RestClient {{MODULE}}RestClient) {
//         var adapter = RestClientAdapter.create({{MODULE}}RestClient);
//         var factory = HttpServiceProxyFactory
//                 .builderFor(adapter)
//                 .build();
//         return factory.createClient({{NAME}}Client.class);
//     }
// }
