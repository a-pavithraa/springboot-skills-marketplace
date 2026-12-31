package {{PACKAGE}}.config;

import {{PACKAGE}}.shared.DomainException;
import {{PACKAGE}}.shared.ResourceNotFoundException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.*;
import org.springframework.validation.FieldError;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.context.request.WebRequest;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;

/**
 * Global exception handler answering with ProblemDetail (RFC 9457).
 *
 * <p>Extending ResponseEntityExceptionHandler keeps Spring MVC's own errors (an unknown path, a wrong method, an
 * unreadable body) at their 4xx: without it, the catch-all below would turn them into 500s.
 */
@RestControllerAdvice
class GlobalExceptionHandler extends ResponseEntityExceptionHandler {
    private static final Logger LOG = LoggerFactory.getLogger(GlobalExceptionHandler.class);

    @Override
    protected ResponseEntity<Object> handleMethodArgumentNotValid(
            MethodArgumentNotValidException ex,
            HttpHeaders headers,
            HttpStatusCode status,
            WebRequest request) {

        // A client's mistake, not the server's: no stack trace, and only the field names, since a rejected value can be
        // a password or a token.
        LOG.debug("Validation failed on {}", ex.getFieldErrors().stream().map(FieldError::getField).toList());

        var errors = ex.getAllErrors().stream()
            .map(e -> e.getDefaultMessage())
            .toList();

        ProblemDetail problemDetail = ProblemDetail
            .forStatusAndDetail(HttpStatus.BAD_REQUEST, "Validation failed");
        problemDetail.setTitle("Validation Error");
        problemDetail.setProperty("errors", errors);

        return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(problemDetail);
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

        ProblemDetail problemDetail = ProblemDetail
            .forStatusAndDetail(HttpStatus.NOT_FOUND, e.getMessage());
        problemDetail.setTitle("Resource Not Found");

        return problemDetail;
    }

    @ExceptionHandler(Exception.class)
    public ProblemDetail handleUnexpected(Exception e) {
        LOG.error("Unexpected exception", e);

        ProblemDetail problemDetail = ProblemDetail
            .forStatusAndDetail(HttpStatus.INTERNAL_SERVER_ERROR, "An unexpected error occurred");

        return problemDetail;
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
