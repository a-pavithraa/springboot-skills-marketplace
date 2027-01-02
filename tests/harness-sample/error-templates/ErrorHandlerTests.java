package com.acme.shop;

import static org.assertj.core.api.Assertions.assertThat;

import com.acme.shop.shared.DomainException;
import com.acme.shop.shared.ResourceNotFoundException;
import jakarta.validation.Constraint;
import jakarta.validation.ConstraintValidator;
import jakarta.validation.ConstraintValidatorContext;
import jakarta.validation.Payload;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import jakarta.validation.constraints.Size;
import jakarta.validation.constraintvalidation.SupportedValidationTarget;
import jakarta.validation.constraintvalidation.ValidationTarget;
import java.lang.annotation.Retention;
import java.lang.annotation.RetentionPolicy;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.resttestclient.autoconfigure.AutoConfigureRestTestClient;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.springframework.http.MediaType;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.security.authentication.BadCredentialsException;
import org.springframework.test.web.servlet.client.RestTestClient;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

/** What a client gets for each kind of failure, with exception-handler.java as the project's handler. */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@AutoConfigureRestTestClient
@Import({ErrorHandlerTests.Api.class, ErrorHandlerTests.Secrets.class})
class ErrorHandlerTests {

    @Autowired
    RestTestClient client;

    @ParameterizedTest
    @ValueSource(strings = {"/secret-service", "/secret-controller"})
    void aUserWithoutTheRoleIsRefused(String uri) {
        client.get()
                .uri(uri)
                .headers(headers -> headers.setBasicAuth("user", "pw"))
                .exchange()
                .expectStatus()
                .isForbidden();
    }

    @ParameterizedTest
    @ValueSource(strings = {"/secret-service", "/secret-controller", "/login"})
    void aCallerWhoIsNotLoggedInIsAskedToLogIn(String uri) {
        client.get()
                .uri(uri)
                .exchange()
                .expectStatus()
                .isUnauthorized()
                .expectHeader()
                .exists("WWW-Authenticate");
    }

    @Test
    void anInvalidBodyNamesEachField() {
        client.post()
                .uri("/body")
                .contentType(MediaType.APPLICATION_JSON)
                .body("{\"name\": \" \", \"password\": \"hunter2\"}")
                .exchange()
                .expectStatus()
                .isBadRequest()
                .expectBody()
                .jsonPath("$.title")
                .isEqualTo("Bad Request")
                .jsonPath("$.errors.length()")
                .isEqualTo(2)
                .jsonPath("$.errors[?(@.field == 'name')].code")
                .isEqualTo("NotBlank")
                .jsonPath("$.errors[?(@.field == 'name')].message")
                .isEqualTo("must not be blank")
                .jsonPath("$.errors[?(@.field == 'password')].code")
                .isEqualTo("Size");
    }

    @Test
    void anInvalidBodyIsNotQuoted() {
        client.post()
                .uri("/body")
                .contentType(MediaType.APPLICATION_JSON)
                .body("{\"name\": \"Ann\", \"password\": \"hunter2\"}")
                .exchange()
                .expectBody(String.class)
                .value(body -> assertThat(body).contains("password").doesNotContain("hunter2"));
    }

    @Test
    void anInvalidParameterIsNamedToo() {
        client.get()
                .uri("/parameter?size=0")
                .exchange()
                .expectStatus()
                .isBadRequest()
                .expectBody()
                .jsonPath("$.errors[0].field")
                .isEqualTo("size")
                .jsonPath("$.errors[0].code")
                .isEqualTo("Min")
                .jsonPath("$.errors[0].message")
                .isEqualTo("must be greater than or equal to 1");
    }

    /** The client knows the name in the request, not the Java one. */
    @ParameterizedTest
    @CsvSource({"/renamed-parameter?page-size=0, page-size", "/renamed-header, X-Page-Size", "/renamed-path/0, page-size"})
    void anInvalidParameterHasItsNameInTheRequest(String uri, String field) {
        client.get()
                .uri(uri)
                .header("X-Page-Size", "0")
                .exchange()
                .expectStatus()
                .isBadRequest()
                .expectBody()
                .jsonPath("$.errors[0].field")
                .isEqualTo(field);
    }

    /** With a constraint on any parameter, Spring reports the body's errors through the other method too. */
    @Test
    void anInvalidBodyBesideAConstrainedParameterNamesItsFields() {
        client.post()
                .uri("/body-and-parameter?size=5")
                .contentType(MediaType.APPLICATION_JSON)
                .body("{\"name\": \" \", \"password\": \"long enough\"}")
                .exchange()
                .expectStatus()
                .isBadRequest()
                .expectBody()
                .jsonPath("$.errors[0].field")
                .isEqualTo("name");
    }

    /** One wrong by itself, and the two together. Spring lets a request through that breaks only the second rule. */
    @Test
    void parametersThatDoNotFitTogetherAreReported() {
        client.get()
                .uri("/range?from=5&to=-1")
                .exchange()
                .expectStatus()
                .isBadRequest()
                .expectBody()
                .jsonPath("$.errors.length()")
                .isEqualTo(2)
                .jsonPath("$.errors[0].field")
                .isEqualTo("to")
                .jsonPath("$.errors[1].field")
                .isEqualTo("parameters")
                .jsonPath("$.errors[1].code")
                .isEqualTo("Ascending")
                .jsonPath("$.errors[1].message")
                .isEqualTo("from must not be after to");
    }

    /** Spring's own message for it quotes the value. */
    @Test
    void aFormFieldOfTheWrongTypeIsNamedWithoutItsValue() {
        client.get()
                .uri("/form?size=hunter2")
                .exchange()
                .expectStatus()
                .isBadRequest()
                .expectBody(String.class)
                .value(body -> assertThat(body)
                        .contains("\"field\":\"size\"", "\"code\":\"typeMismatch\"")
                        .doesNotContain("hunter2"));
    }

    @Test
    void anAnswerThatBreaksItsOwnConstraintsIsTheServersFault() {
        client.get().uri("/broken-answer").exchange().expectStatus().isEqualTo(500);
    }

    @Test
    void aMissingResourceKeepsTheStatusPhraseAsTitle() {
        client.get()
                .uri("/missing")
                .exchange()
                .expectStatus()
                .isNotFound()
                .expectBody()
                .jsonPath("$.title")
                .isEqualTo("Not Found")
                .jsonPath("$.detail")
                .isEqualTo("No product P-1");
    }

    @Test
    void aBrokenBusinessRuleHasItsCode() {
        client.get()
                .uri("/rule")
                .exchange()
                .expectStatus()
                .isEqualTo(422)
                .expectBody()
                .jsonPath("$.code")
                .isEqualTo("INSUFFICIENT_STOCK");
    }

    @Test
    void anythingElseIsA500WithoutItsMessage() {
        client.get()
                .uri("/bug")
                .exchange()
                .expectStatus()
                .isEqualTo(500)
                .expectBody(String.class)
                .value(body -> assertThat(body).doesNotContain("jdbc:"));
    }

    record Signup(@NotBlank String name, @Size(min = 8) String password) {}

    record Page(int size) {}

    @Constraint(validatedBy = AscendingValidator.class)
    @Retention(RetentionPolicy.RUNTIME)
    @interface Ascending {
        String message() default "from must not be after to";

        Class<?>[] groups() default {};

        Class<? extends Payload>[] payload() default {};
    }

    @SupportedValidationTarget(ValidationTarget.PARAMETERS)
    static class AscendingValidator implements ConstraintValidator<Ascending, Object[]> {
        @Override
        public boolean isValid(Object[] range, ConstraintValidatorContext context) {
            return (int) range[0] <= (int) range[1];
        }
    }

    static class Secrets {
        @PreAuthorize("hasRole('ADMIN')")
        String read() {
            return "secret";
        }
    }

    @RestController
    static class Api {
        private final Secrets secrets;

        Api(Secrets secrets) {
            this.secrets = secrets;
        }

        @GetMapping("/secret-service")
        String secretService() {
            return secrets.read();
        }

        @PreAuthorize("hasRole('ADMIN')")
        @GetMapping("/secret-controller")
        String secretController() {
            return "secret";
        }

        @GetMapping("/login")
        void login() {
            throw new BadCredentialsException("no such user");
        }

        @PostMapping("/body")
        void body(@Valid @RequestBody Signup signup) {}

        @PostMapping("/body-and-parameter")
        void bodyAndParameter(@Valid @RequestBody Signup signup, @RequestParam @Min(1) int size) {}

        @GetMapping("/parameter")
        void parameter(@RequestParam @Min(1) int size) {}

        @GetMapping("/renamed-parameter")
        void renamedParameter(@RequestParam("page-size") @Min(1) int limit) {}

        @GetMapping("/renamed-header")
        void renamedHeader(@RequestHeader(name = "X-Page-Size") @Min(1) int limit) {}

        @GetMapping("/renamed-path/{page-size}")
        void renamedPath(@PathVariable("page-size") @Min(1) int limit) {}

        @GetMapping("/form")
        void form(@Valid Page page) {}

        @Ascending
        @GetMapping("/range")
        void range(@RequestParam @Min(0) int from, @RequestParam @Min(0) int to) {}

        @GetMapping("/broken-answer")
        @Size(min = 5) String brokenAnswer() {
            return "abc";
        }

        @GetMapping("/missing")
        void missing() {
            throw new ResourceNotFoundException("No product P-1");
        }

        @GetMapping("/rule")
        void rule() {
            throw new DomainException("INSUFFICIENT_STOCK", "Only 2 left");
        }

        @GetMapping("/bug")
        void bug() {
            throw new IllegalStateException("jdbc:postgresql://db-internal/shop");
        }
    }
}
