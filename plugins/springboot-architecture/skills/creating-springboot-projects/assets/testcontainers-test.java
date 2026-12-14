package {{PACKAGE}};

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.test.web.servlet.client.RestTestClient;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Integration test with Testcontainers (Spring Boot 4).
 *
 * @IntegrationTest is the project's one shared test configuration: @SpringBootTest on a random port,
 * @AutoConfigureRestTestClient (Boot 4 no longer configures HTTP test clients for @SpringBootTest alone) and an
 * @Import of the TestcontainersConfiguration Initializr generates, whose @Bean @ServiceConnection method starts
 * PostgreSQL. Copy it from writing-springboot-tests (integration-test-annotation.java). Every integration test
 * carries it and nothing else, so they share one Spring context and one container.
 */
@IntegrationTest
class {{NAME}}IntegrationTest {

    @Autowired
    RestTestClient client;

    @Test
    void contextLoads() {
        // Verifies Spring context starts with Testcontainers
    }

    @Test
    void healthEndpointReturnsUp() {
        client.get()
                .uri("/actuator/health")
                .exchange()
                .expectStatus().isOk()
                .expectBody(String.class)
                .value(body -> assertThat(body).contains("UP"));
    }

    // Add more integration tests here
}

// ============================================================
// EXAMPLE: ProductController Integration Test
// ============================================================

// @IntegrationTest
// class ProductControllerIntegrationTest {
//
//     @Autowired
//     RestTestClient client;
//
//     @Autowired
//     ProductRepository productRepository;
//
//     @BeforeEach
//     void setUp() {
//         productRepository.deleteAll();
//     }
//
//     @Test
//     void shouldCreateProduct() {
//         var request = new CreateProductRequest(
//             ProductDetails.of("Test Product", "Description")
//         );
//
//         CreateProductResponse response = client.post()
//                 .uri("/api/products")
//                 .body(request)
//                 .exchange()
//                 .expectStatus().isCreated()
//                 .expectBody(CreateProductResponse.class)
//                 .returnResult()
//                 .getResponseBody();
//
//         assertThat(response.code()).isNotNull();
//     }
//
//     @Test
//     void shouldReturnNotFoundForMissingProduct() {
//         client.get()
//                 .uri("/api/products/NONEXISTENT")
//                 .exchange()
//                 .expectStatus().isNotFound()
//                 .expectBody(ProblemDetail.class);
//     }
// }

// ============================================================
// EXAMPLE: Repository Test with @DataJpaTest
// ============================================================

// @PersistenceTest   // writing-springboot-tests: persistence-test-annotation.java (@DataJpaTest + the containers)
// class ProductRepositoryTest {
//
//     @Autowired
//     ProductRepository repository;
//
//     @Test
//     void shouldFindBySku() {
//         var product = ProductEntity.create(
//             ProductSKU.of("TEST-001"),
//             ProductDetails.of("Test", "Desc"),
//             Price.of(new BigDecimal("10.00")),
//             Quantity.of(100)
//         );
//         repository.save(product);
//
//         var found = repository.findBySku(ProductSKU.of("TEST-001"));
//
//         assertThat(found).isPresent();
//         assertThat(found.get().getSku().code()).isEqualTo("TEST-001");
//     }
// }
