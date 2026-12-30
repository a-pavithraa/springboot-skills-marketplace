package {{PACKAGE}}.{{MODULE}}.rest;

import {{PACKAGE}}.{{MODULE}}.domain.*;
import {{PACKAGE}}.{{MODULE}}.domain.models.{{NAME}}VM;
import {{PACKAGE}}.{{MODULE}}.domain.vo.{{NAME}}Code;
import {{PACKAGE}}.shared.PagedResult;
import jakarta.validation.Valid;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import static org.springframework.http.HttpStatus.CREATED;

/**
 * REST Controller template.
 *
 * Key principles:
 * - Use Value Objects in @PathVariable (requires Spring Converter)
 * - Validate with @Valid
 * - Page every list: a size limit and a stable sort, so one request can't load the table
 * - Delegate to services - no business logic here
 * - Return appropriate HTTP status codes
 */
@RestController
@RequestMapping("/api/{{MODULE}}")
class {{NAME}}Controller {
    private static final int MAX_SIZE = 100;

    private final {{NAME}}Service service;
    private final {{NAME}}QueryService queryService;

    {{NAME}}Controller({{NAME}}Service service, {{NAME}}QueryService queryService) {
        this.service = service;
        this.queryService = queryService;
    }

    // ==================== READ OPERATIONS ====================

    @GetMapping
    PagedResult<{{NAME}}VM> findAll(
            // The ceiling keeps page * size, the offset Spring Data computes as an int, from overflowing into a 500.
            @RequestParam(defaultValue = "0") @Min(0) @Max(Integer.MAX_VALUE / MAX_SIZE) int page,
            @RequestParam(defaultValue = "20") @Min(1) @Max(MAX_SIZE) int size) {
        return queryService.findAll(page, size);
    }

    @GetMapping("/active")
    PagedResult<{{NAME}}VM> findAllActive(
            // The ceiling keeps page * size, the offset Spring Data computes as an int, from overflowing into a 500.
            @RequestParam(defaultValue = "0") @Min(0) @Max(Integer.MAX_VALUE / MAX_SIZE) int page,
            @RequestParam(defaultValue = "20") @Min(1) @Max(MAX_SIZE) int size) {
        return queryService.findAllActive(page, size);
    }

    @GetMapping("/{code}")
    ResponseEntity<{{NAME}}VM> findByCode(@PathVariable {{NAME}}Code code) {
        return ResponseEntity.ok(queryService.getByCode(code));
    }

    // ==================== WRITE OPERATIONS ====================

    @PostMapping
    ResponseEntity<Create{{NAME}}Response> create(@RequestBody @Valid Create{{NAME}}Request request) {
        var cmd = new Create{{NAME}}Cmd(request.details());
        var code = service.create(cmd);
        return ResponseEntity.status(CREATED).body(new Create{{NAME}}Response(code.code()));
    }

    @PatchMapping("/{code}/activate")
    ResponseEntity<Void> activate(@PathVariable {{NAME}}Code code) {
        service.activate(code);
        return ResponseEntity.ok().build();
    }

    @PatchMapping("/{code}/deactivate")
    ResponseEntity<Void> deactivate(@PathVariable {{NAME}}Code code) {
        service.deactivate(code);
        return ResponseEntity.ok().build();
    }
}

// ============================================================
// REQUEST/RESPONSE DTOs
// ============================================================

// package {{PACKAGE}}.{{MODULE}}.rest;
//
// import {{PACKAGE}}.{{MODULE}}.domain.vo.{{NAME}}Details;
// import jakarta.validation.Valid;
// import jakarta.validation.constraints.NotNull;
//
// public record Create{{NAME}}Request(@NotNull @Valid {{NAME}}Details details) {}

// package {{PACKAGE}}.{{MODULE}}.rest;
//
// public record Create{{NAME}}Response(String code) {}

// ============================================================
// SPRING CONVERTER - For @PathVariable binding
// ============================================================

// The {{NAME}}Code path variables need a Converter<String, {{NAME}}Code>: spring-converter.java, with {{NAME}}Code as
// its {{NAME}}.
