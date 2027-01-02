package com.acme.shop;

import static org.assertj.core.api.Assertions.assertThat;

import com.acme.shop.products.client.CreateProductRequest;
import com.acme.shop.products.client.ProductDTO;
import com.acme.shop.products.service.ProductIntegrationService;
import com.acme.shop.products.service.ProductService;
import com.acme.shop.shared.ResourceNotFoundException;
import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.resttestclient.autoconfigure.AutoConfigureRestTestClient;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.client.RestTestClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/**
 * What a client gets when the service behind this one fails, with http-service-client.java, resilience-service.java
 * and exception-handler.java. The other service's own words, {@link #THEIR_DETAIL}, must never reach the client.
 * It runs once for each HTTP client that Spring Boot can pick by itself, named in the property http.client.
 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@AutoConfigureRestTestClient
@Import(CallFailureTests.Api.class)
class CallFailureTests {
    private static final String THEIR_DETAIL = "db-internal-42 is down";
    private static final AtomicInteger CALLS = new AtomicInteger();
    private static final AtomicReference<String> USER_AGENT = new AtomicReference<>();
    private static final HttpServer OTHER_SERVICE = start();

    @Autowired
    RestTestClient client;

    @DynamicPropertySource
    static void otherService(DynamicPropertyRegistry registry) {
        String host = OTHER_SERVICE.getAddress().getHostString();
        registry.add(
                "spring.http.serviceclient.products.base-url",
                () -> "http://" + host + ":" + OTHER_SERVICE.getAddress().getPort());
        registry.add("spring.http.serviceclient.products.read-timeout", () -> "500ms");
        registry.add("spring.http.serviceclient.products.apiversion.insert.header", () -> "API-Version");
    }

    @AfterAll
    static void stop() {
        OTHER_SERVICE.stop(0);
    }

    @BeforeEach
    void noCallsYet() {
        CALLS.set(0);
    }

    @Test
    void aGoodAnswerComesThrough() {
        client.get()
                .uri("/products/200")
                .exchange()
                .expectStatus()
                .isOk()
                .expectBody()
                .jsonPath("$.name")
                .isEqualTo("Lamp");
        assertThat(USER_AGENT.get()).startsWith(System.getProperty("http.client"));
    }

    @ParameterizedTest(name = "{2}: {1}")
    @CsvSource({
        "404, 404, it has no such product",
        "400, 500, it refused our request",
        "401, 500, it refused our credentials",
        "500, 502, it has a bug",
        "502, 503, its gateway got no answer",
        "503, 503, it is down",
        "504, 503, its gateway timed out",
        "601, 502, its answer isn't JSON",
        "602, 503, it closed the connection",
        "603, 503, it didn't answer in time",
        "604, 503, it stopped halfway through its answer",
        "605, 503, it closed the connection halfway through its answer",
        "606, 503, it sent its headers and then nothing",
        "607, 502, its answer is empty",
        "608, 502, its answer has no readable content type"
    })
    void eachFailureHasItsStatus(int theirs, int ours, String what) {
        client.get()
                .uri("/products/" + theirs)
                .exchange()
                .expectStatus()
                .isEqualTo(ours)
                .expectBody(String.class)
                .value(body -> assertThat(body).isNotNull().doesNotContain(THEIR_DETAIL, "127.0.0.1"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"/search", "/search/v1", "/search/v2"})
    void everySearchIsTranslatedToo(String uri) {
        client.get().uri(uri + "?q=503").exchange().expectStatus().isEqualTo(503);
    }

    /** A list that isn't there is a wrong URL, not an empty list, and never a null one. */
    @Test
    void aMissingListIsNotAnEmptyOne() {
        client.get().uri("/products").exchange().expectStatus().isEqualTo(500);
    }

    /** Spring returns null for it, which the caller of a list or a create doesn't expect. */
    @Test
    void anEmptyAnswerIsNotASuccess() {
        client.get().uri("/search?q=607").exchange().expectStatus().isEqualTo(502);
        client.post().uri("/products/607").exchange().expectStatus().isEqualTo(502);
    }

    @Test
    void aConflictBecomesOurOwnError() {
        client.post()
                .uri("/products/409")
                .exchange()
                .expectStatus()
                .isEqualTo(422)
                .expectBody(String.class)
                .value(body -> assertThat(body).contains("ALREADY_EXISTS").doesNotContain(THEIR_DETAIL));
    }

    @ParameterizedTest(name = "a {0} is asked for {1} times")
    @CsvSource({"404, 1, 404", "400, 1, 500", "500, 1, 502", "503, 4, 503"})
    void onlyAFailureThatCanPassIsRetried(int theirs, int calls, int ours) {
        client.get().uri("/retried/" + theirs).exchange().expectStatus().isEqualTo(ours);
        assertThat(CALLS).hasValue(calls);
    }

    @Test
    void aWriteIsSentOnce() {
        client.post().uri("/products/503").exchange().expectStatus().isEqualTo(503);
        assertThat(CALLS).hasValue(1);
    }

    private static HttpServer start() {
        try {
            HttpServer server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
            server.setExecutor(Executors.newCachedThreadPool());
            server.createContext("/api/products", CallFailureTests::answer);
            server.start();
            return server;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** The id or words asked for, or the name of the product to create, is the status to answer with; 601 up break. */
    private static void answer(HttpExchange exchange) throws IOException {
        CALLS.incrementAndGet();
        USER_AGENT.set(exchange.getRequestHeaders().getFirst("User-Agent"));
        String path = exchange.getRequestURI().toString();
        String request = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
        int wanted = "POST".equals(exchange.getRequestMethod())
                ? Integer.parseInt(request.replaceAll("\\D", ""))
                : "/api/products".equals(path) ? 404 : Integer.parseInt(path.replaceAll("\\D", ""));
        String json = wanted == 200
                ? "{\"id\":200,\"name\":\"Lamp\"}"
                : "{\"status\":" + wanted + ",\"detail\":\"" + THEIR_DETAIL + "\"}";
        switch (wanted) {
            case 601 -> send(exchange, 200, "{\"name\": " + THEIR_DETAIL);
            case 602 -> exchange.close();
            case 603 -> {
                pause();
                send(exchange, 200, json);
            }
            case 604 -> {
                sendStart(exchange, "{\"name\": \"La");
                pause();
                exchange.close();
            }
            case 605 -> {
                sendStart(exchange, "{\"name\": \"La");
                exchange.close();
            }
            case 606 -> {
                sendStart(exchange, "");
                pause();
                exchange.close();
            }
            case 607 -> {
                exchange.sendResponseHeaders(200, -1);
                exchange.close();
            }
            case 608 -> send(exchange, 200, "garbage", json);
            default -> send(exchange, wanted, json);
        }
    }

    private static void send(HttpExchange exchange, int status, String body) throws IOException {
        send(exchange, status, "application/json", body);
    }

    private static void send(HttpExchange exchange, int status, String type, String body) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", type);
        exchange.sendResponseHeaders(status, bytes.length);
        try (exchange) {
            exchange.getResponseBody().write(bytes);
        } catch (IOException e) {
            // The client gave up waiting.
        }
    }

    private static void sendStart(HttpExchange exchange, String start) throws IOException {
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(200, 1000);
        exchange.getResponseBody().write(start.getBytes(StandardCharsets.UTF_8));
        exchange.getResponseBody().flush();
    }

    private static void pause() {
        try {
            Thread.sleep(1500);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    @RestController
    static class Api {
        private final ProductIntegrationService products;
        private final ProductService retried;

        Api(ProductIntegrationService products, ProductService retried) {
            this.products = products;
            this.retried = retried;
        }

        @GetMapping("/products")
        List<ProductDTO> all() {
            return products.fetchAll();
        }

        @GetMapping("/search")
        List<ProductDTO> search(@RequestParam String q) {
            return products.search(q);
        }

        @GetMapping("/search/v1")
        List<ProductDTO> searchV1(@RequestParam String q) {
            return products.searchV1(q);
        }

        @GetMapping("/search/v2")
        List<ProductDTO> searchV2(@RequestParam String q) {
            return products.searchV2(q);
        }

        @GetMapping("/products/{id}")
        ProductDTO one(@PathVariable Long id) {
            return products.fetchById(id).orElseThrow(() -> new ResourceNotFoundException("No product " + id));
        }

        @GetMapping("/retried/{id}")
        ProductDTO retried(@PathVariable Long id) {
            return retried.getById(id).orElseThrow(() -> new ResourceNotFoundException("No product " + id));
        }

        @PostMapping("/products/{name}")
        ProductDTO create(@PathVariable String name) {
            return products.create(new CreateProductRequest(name));
        }
    }
}
