package {{PACKAGE}}.{{MODULE}}.rest;

import {{PACKAGE}}.IntegrationTest;
import {{PACKAGE}}.shared.PagedResult;
import {{PACKAGE}}.{{MODULE}}.domain.models.{{NAME}}VM;
import {{PACKAGE}}.{{MODULE}}.domain.vo.{{NAME}}Details;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.core.ParameterizedTypeReference;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.client.RestTestClient;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * HTTP test for controller.java, with RestTestClient (Spring Boot 4's replacement for TestRestTemplate).
 *
 * @IntegrationTest is the project's one shared configuration (writing-springboot-tests:
 * integration-test-annotation.java): a random port, an auto-configured RestTestClient, the database container, and
 * the reset that empties the tables after each test. So each test creates the rows it reads, and asserts on them by
 * code, not on counts.
 *
 * For the controller's own logic without the database, see writing-springboot-tests: webmvc-slice-test.java.
 * For a versioned API (api-versioning-config.java), the injected client needs an ApiVersionInserter first: Boot's
 * auto-configured one has none, and .apiVersion("1.0") on a request then throws IllegalStateException. Declare a
 * RestTestClientBuilderCustomizer bean in the test configuration that calls
 * builder.apiVersionInserter(ApiVersionInserter.useHeader("X-API-Version")), the header the server reads.
 */
@IntegrationTest
class {{NAME}}ControllerIntegrationTest {

    @Autowired
    RestTestClient client;

    // ==================== POST, then GET ====================

    @Test
    void createsAndReadsBack() {
        String code = create("Arc lamp", "A lamp");

        {{NAME}}VM item = client.get()
                .uri("/api/{{MODULE}}/{code}", code)
                .exchange()
                .expectStatus().isOk()
                .expectBody({{NAME}}VM.class)
                .returnResult()
                .getResponseBody();

        assertThat(item).isNotNull();
        assertThat(item.code()).isEqualTo(code);
        assertThat(item.name()).isEqualTo("Arc lamp");
    }

    @Test
    void anUnknownCodeIsNotFound() {
        client.get()
                .uri("/api/{{MODULE}}/{code}", "NONEXISTENT")
                .exchange()
                .expectStatus().isNotFound();
    }

    @Test
    void aRequestWithoutDetailsIsRejected() {
        client.post()
                .uri("/api/{{MODULE}}")
                .contentType(MediaType.APPLICATION_JSON)
                .body("{}")
                .exchange()
                .expectStatus().isBadRequest();
    }

    // ==================== PAGES ====================

    @Test
    void listsAPageWithItsTotal() {
        String code = create("Arc lamp", "A lamp");

        PagedResult<{{NAME}}VM> page = client.get()
                .uri("/api/{{MODULE}}?page=0&size=10")
                .exchange()
                .expectStatus().isOk()
                .expectBody(new ParameterizedTypeReference<PagedResult<{{NAME}}VM>>() {})
                .returnResult()
                .getResponseBody();

        assertThat(page).isNotNull();
        assertThat(page.items()).extracting({{NAME}}VM::code).contains(code);
        assertThat(page.size()).isEqualTo(10);
        assertThat(page.total()).isPositive();
    }

    @Test
    void aPageSizeOverTheLimitIsRejected() {
        client.get()
                .uri("/api/{{MODULE}}?size=101")
                .exchange()
                .expectStatus().isBadRequest();
    }

    // ==================== PATCH ====================

    @Test
    void anActivatedItemIsListedAsActive() {
        String code = create("Arc lamp", "A lamp");

        client.patch()
                .uri("/api/{{MODULE}}/{code}/activate", code)
                .exchange()
                .expectStatus().isOk();

        PagedResult<{{NAME}}VM> active = client.get()
                .uri("/api/{{MODULE}}/active")
                .exchange()
                .expectStatus().isOk()
                .expectBody(new ParameterizedTypeReference<PagedResult<{{NAME}}VM>>() {})
                .returnResult()
                .getResponseBody();

        assertThat(active).isNotNull();
        assertThat(active.items()).extracting({{NAME}}VM::code).contains(code);
    }

    private String create(String name, String description) {
        Create{{NAME}}Response created = client.post()
                .uri("/api/{{MODULE}}")
                .body(new Create{{NAME}}Request(new {{NAME}}Details(name, description)))
                .exchange()
                .expectStatus().isCreated()
                .expectBody(Create{{NAME}}Response.class)
                .returnResult()
                .getResponseBody();
        assertThat(created).isNotNull();
        return created.code();
    }
}
