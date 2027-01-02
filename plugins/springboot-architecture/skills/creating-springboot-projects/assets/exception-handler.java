package {{PACKAGE}}.config;

import {{PACKAGE}}.shared.DependencyFailedException;
import {{PACKAGE}}.shared.DependencyUnavailableException;
import {{PACKAGE}}.shared.DomainException;
import {{PACKAGE}}.shared.ResourceNotFoundException;
import org.jspecify.annotations.Nullable;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.MessageSourceResolvable;
import org.springframework.core.MethodParameter;
import org.springframework.core.annotation.MergedAnnotations;
import org.springframework.http.*;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.security.core.AuthenticationException;
import org.springframework.util.StringUtils;
import org.springframework.validation.FieldError;
import org.springframework.validation.ObjectError;
import org.springframework.validation.method.ParameterErrors;
import org.springframework.validation.method.ParameterValidationResult;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.context.request.WebRequest;
import org.springframework.web.method.annotation.HandlerMethodValidationException;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;

import java.util.List;
import java.util.Objects;
import java.util.stream.Stream;

/**
 * Global exception handler answering with ProblemDetail (RFC 9457).
 *
 * <p>Extending ResponseEntityExceptionHandler keeps Spring MVC's own errors (an unknown path, a wrong method, an
 * unreadable body) at their 4xx: without it, the catch-all below would turn them into 500s.
 *
 * <p>No answer sets a title: without a type of its own, a problem's title is its status phrase (RFC 9457, 4.2.1).
 */
@RestControllerAdvice
class GlobalExceptionHandler extends ResponseEntityExceptionHandler {
    private static final Logger LOG = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    /**
     * Spring Security answers these: 401 or 403, with its own headers. Without this method, the catch-all below turns
     * a denial from {@code @PreAuthorize} into a 500. In a project without Spring Security, delete this method and its
     * two imports. Leave renderUnhandledExceptions off: it answers 500 before Spring Security sees the exception.
     */
    @ExceptionHandler({AccessDeniedException.class, AuthenticationException.class})
    void leaveToSpringSecurity(RuntimeException e) {
        throw e;
    }

    /** A validated body or form. */
    @Override
    protected ResponseEntity<Object> handleMethodArgumentNotValid(
            MethodArgumentNotValidException ex,
            HttpHeaders headers,
            HttpStatusCode status,
            WebRequest request) {
        return validationFailed(ex.getAllErrors().stream().map(InvalidField::of).toList());
    }

    /** Constraints on the controller method's own parameters; then a body's errors arrive here too. */
    @Override
    protected @Nullable ResponseEntity<Object> handleHandlerMethodValidationException(
            HandlerMethodValidationException ex,
            HttpHeaders headers,
            HttpStatusCode status,
            WebRequest request) {
        if (ex.isForReturnValue()) {
            LOG.error("The answer breaks its own constraints", ex);
            return super.handleHandlerMethodValidationException(ex, headers, status, request);
        }
        return validationFailed(Stream.concat(
            ex.getParameterValidationResults().stream().flatMap(InvalidField::of),
            ex.getCrossParameterValidationResults().stream().map(error -> InvalidField.of("parameters", error))).toList());
    }

    private static ResponseEntity<Object> validationFailed(List<InvalidField> errors) {
        // A client's mistake, not the server's: no stack trace, and only the field names, since a rejected value can be
        // a password or a token.
        LOG.debug("Validation failed on {}", errors.stream().map(InvalidField::field).toList());

        ProblemDetail problemDetail = ProblemDetail
            .forStatusAndDetail(HttpStatus.BAD_REQUEST, "Validation failed");
        problemDetail.setProperty("errors", errors);

        return ResponseEntity.badRequest().body(problemDetail);
    }

    /**
     * field and code are for the client's program (code is the constraint, such as NotBlank); message is for people. It is
     * the constraint's own text: on a secret, use none that quotes the value with ${validatedValue}, as Hibernate
     * Validator's LuhnCheck does. A map's key is part of the field.
     */
    record InvalidField(String field, String code, String message) {

        static InvalidField of(ObjectError error) {
            if (error instanceof FieldError field) {
                // Spring's message for a value of the wrong type quotes the value.
                return field.isBindingFailure()
                    ? new InvalidField(field.getField(), codeOf(error), "has the wrong type")
                    : of(field.getField(), error);
            }
            return of(error.getObjectName(), error);
        }

        static Stream<InvalidField> of(ParameterValidationResult result) {
            if (result instanceof ParameterErrors body) {
                return body.getAllErrors().stream().map(InvalidField::of);
            }
            String parameter = nameInRequest(result.getMethodParameter());
            return result.getResolvableErrors().stream().map(error -> of(parameter, error));
        }

        /** page-size for {@code @RequestParam("page-size") int limit}; likewise a header, a cookie or a path variable. */
        private static String nameInRequest(MethodParameter parameter) {
            return MergedAnnotations.from(parameter.getParameterAnnotations()).stream()
                .filter(annotation -> annotation.getType().getPackage().equals(RequestParam.class.getPackage()))
                .flatMap(annotation -> annotation.getValue("name", String.class).stream())
                .filter(StringUtils::hasText)
                .findFirst()
                .orElseGet(() -> Objects.requireNonNullElse(parameter.getParameterName(), "parameter"));
        }

        private static InvalidField of(String field, MessageSourceResolvable error) {
            return new InvalidField(
                field, codeOf(error), Objects.requireNonNullElse(error.getDefaultMessage(), "is not valid"));
        }

        /** Spring lists the codes from NotBlank.order.name to NotBlank. */
        private static String codeOf(MessageSourceResolvable error) {
            String[] codes = error.getCodes();
            return codes == null || codes.length == 0 ? "Invalid" : codes[codes.length - 1];
        }
    }

    // A broken business rule. Use the status the API contract gives each case. The code tells apart errors that share a
    // status but need a different action from the client, so it doesn't have to parse the detail.
    @ExceptionHandler(DomainException.class)
    public ProblemDetail handleDomainException(DomainException e) {
        LOG.info("Domain exception {}: {}", e.getCode(), e.getMessage());

        ProblemDetail problemDetail = ProblemDetail
            .forStatusAndDetail(HttpStatus.UNPROCESSABLE_CONTENT, e.getMessage());
        problemDetail.setProperty("code", e.getCode());

        return problemDetail;
    }

    @ExceptionHandler(ResourceNotFoundException.class)
    public ProblemDetail handleNotFound(ResourceNotFoundException e) {
        LOG.info("Resource not found: {}", e.getMessage());

        return ProblemDetail.forStatusAndDetail(HttpStatus.NOT_FOUND, e.getMessage());
    }

    // Another service's failure. Its answer stays in the log: the body is a contract with this service, not with the
    // client, and can name hosts or quote data. 503 tells the client that trying again can help, 502 that it won't.
    // A project that calls no other service needs neither handler, nor their exceptions.
    @ExceptionHandler(DependencyUnavailableException.class)
    public ProblemDetail handleUnavailable(DependencyUnavailableException e) {
        LOG.warn(e.getMessage(), e);

        return ProblemDetail.forStatusAndDetail(
            HttpStatus.SERVICE_UNAVAILABLE, "A service this request needs is unavailable. Try again later.");
    }

    @ExceptionHandler(DependencyFailedException.class)
    public ProblemDetail handleFailed(DependencyFailedException e) {
        LOG.error(e.getMessage(), e);

        return ProblemDetail.forStatusAndDetail(
            HttpStatus.BAD_GATEWAY, "A service this request needs gave no usable answer.");
    }

    @ExceptionHandler(Exception.class)
    public ProblemDetail handleUnexpected(Exception e) {
        LOG.error("Unexpected exception", e);

        return ProblemDetail
            .forStatusAndDetail(HttpStatus.INTERNAL_SERVER_ERROR, "An unexpected error occurred");
    }
}

// ============================================================
// SHARED EXCEPTIONS
// ============================================================

// package {{PACKAGE}}.shared;
//
// public class DomainException extends RuntimeException {
//     private final String code;
//
//     /** code: stable and machine-readable, such as INSUFFICIENT_STOCK; message: for people. */
//     public DomainException(String code, String message) {
//         super(message);
//         this.code = code;
//     }
//
//     public String getCode() {
//         return code;
//     }
// }

// package {{PACKAGE}}.shared;
//
// public class ResourceNotFoundException extends RuntimeException {
//     public ResourceNotFoundException(String message) {
//         super(message);
//     }
// }

// package {{PACKAGE}}.shared;
//
// /** Another service didn't answer, or said it can't now: the same call can work later. Retry only on this one. */
// public class DependencyUnavailableException extends RuntimeException {
//     /** service: its name, for the log. */
//     public DependencyUnavailableException(String service, Throwable cause) {
//         super(service + " is unavailable", cause);
//     }
// }

// package {{PACKAGE}}.shared;
//
// /** Another service answered with an error of its own or something unreadable: asking again gives the same. */
// public class DependencyFailedException extends RuntimeException {
//     /** service: its name, for the log. */
//     public DependencyFailedException(String service, Throwable cause) {
//         super(service + " gave no usable answer", cause);
//     }
// }
