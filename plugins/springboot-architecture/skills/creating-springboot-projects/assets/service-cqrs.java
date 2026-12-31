package {{PACKAGE}}.{{MODULE}}.domain;

import {{PACKAGE}}.{{MODULE}}.domain.vo.*;
import {{PACKAGE}}.{{MODULE}}.domain.models.{{NAME}}VM;
import {{PACKAGE}}.shared.PagedResult;
import org.springframework.context.ApplicationEventPublisher;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Sort;
import org.springframework.stereotype.Component;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * CQRS Service templates - separate write and read operations.
 *
 * {{NAME}}Service - Write operations (commands), @Transactional
 * {{NAME}}QueryService - Read operations (queries), @Transactional(readOnly = true)
 */

// ============================================================
// WRITE SERVICE - Commands, state changes
// ------------------------------------------------------------
// NOTE: this bundle shows the feature's types in one file for
// readability. Put each type in a file of its own: Java allows one
// public top-level type per file. The services are public because
// the controller, in the rest package, calls them. Each commented
// block that starts with `// package` is a file of its own too.
// ============================================================

@Service
@Transactional
public class {{NAME}}Service {
    private final {{NAME}}Repository repository;
    private final ApplicationEventPublisher eventPublisher;

    {{NAME}}Service({{NAME}}Repository repository, ApplicationEventPublisher eventPublisher) {
        this.repository = repository;
        this.eventPublisher = eventPublisher;
    }

    public {{NAME}}Code create(Create{{NAME}}Cmd cmd) {
        var entity = {{NAME}}Entity.create(cmd.details());
        repository.save(entity);

        eventPublisher.publishEvent(new {{NAME}}Created(
            entity.getCode().code(),
            entity.getDetails().name()
        ));

        return entity.getCode();
    }

    public void activate({{NAME}}Code code) {
        var entity = repository.getByCode(code);
        entity.activate();
        repository.save(entity);

        eventPublisher.publishEvent(new {{NAME}}Activated(code.code()));
    }

    public void deactivate({{NAME}}Code code) {
        var entity = repository.getByCode(code);
        entity.deactivate();
        repository.save(entity);
    }
}

// ============================================================
// READ SERVICE - Queries, no state changes
// ============================================================

@Service
@Transactional(readOnly = true)
public class {{NAME}}QueryService {
    private final {{NAME}}Repository repository;
    private final {{NAME}}Mapper mapper;

    {{NAME}}QueryService({{NAME}}Repository repository, {{NAME}}Mapper mapper) {
        this.repository = repository;
        this.mapper = mapper;
    }

    // Sort on a unique column: without one, the database may return a row on two pages or on none.
    public PagedResult<{{NAME}}VM> findAll(int page, int size) {
        return PagedResult.of(repository.findAll(PageRequest.of(page, size, Sort.by("id"))).map(mapper::toVM));
    }

    public PagedResult<{{NAME}}VM> findAllActive(int page, int size) {
        return PagedResult.of(repository.findAllActive(PageRequest.of(page, size)).map(mapper::toVM));
    }

    public {{NAME}}VM getByCode({{NAME}}Code code) {
        var entity = repository.getByCode(code);
        return mapper.toVM(entity);
    }
}

// ============================================================
// MAPPER - Entity to ViewModel
// ============================================================

@Component
class {{NAME}}Mapper {
    {{NAME}}VM toVM({{NAME}}Entity entity) {
        return new {{NAME}}VM(
            entity.getId().id(),
            entity.getCode().code(),
            entity.getDetails().name(),
            entity.getDetails().description(),
            entity.getStatus().name(),
            entity.getCreatedAt(),
            entity.getUpdatedAt()
        );
    }
}

// ============================================================
// COMMAND - Input for write operations
// ============================================================

// package {{PACKAGE}}.{{MODULE}}.domain;
//
// import {{PACKAGE}}.{{MODULE}}.domain.vo.{{NAME}}Details;
//
// public record Create{{NAME}}Cmd({{NAME}}Details details) {}

// ============================================================
// EVENTS - Published by the write service, for other modules
// ============================================================

// package {{PACKAGE}}.{{MODULE}}.domain;
//
// public record {{NAME}}Created(String code, String name) {}

// package {{PACKAGE}}.{{MODULE}}.domain;
//
// public record {{NAME}}Activated(String code) {}

// ============================================================
// VIEW MODEL - Output for read operations (primitives only)
// ============================================================

// package {{PACKAGE}}.{{MODULE}}.domain.models;
//
// import java.time.Instant;
//
// public record {{NAME}}VM(
//     Long id,
//     String code,
//     String name,
//     String description,
//     String status,
//     Instant createdAt,
//     Instant updatedAt
// ) {}

// ============================================================
// PAGE ENVELOPE - its own file, {{PACKAGE}}/shared/PagedResult.java
// ============================================================

// package {{PACKAGE}}.shared;
//
// import java.util.List;
// import org.springframework.data.domain.Page;
//
// public record PagedResult<T>(List<T> items, int page, int size, long total) {
//     public static <T> PagedResult<T> of(Page<T> found) {
//         return new PagedResult<>(found.getContent(), found.getNumber(), found.getSize(), found.getTotalElements());
//     }
// }
