package {{PACKAGE}}.orders;

import {{PACKAGE}}.IntegrationTest;
import {{PACKAGE}}.orders.domain.OrderService;
import {{PACKAGE}}.orders.domain.PlaceOrder;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.test.context.jdbc.Sql;

import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * Work that finishes after the call returns: an @Async method, an @TransactionalEventListener that runs after
 * commit, and a @Scheduled job. Each test starts the work the way production does and waits for its effect, with a
 * limit. A sleep is slow when it is long and flaky when it is short; a wait with no limit hangs the build.
 *
 * Calling the listener or the @Async method directly tests the handler, not the delivery: it passes when the
 * listener is never registered, runs before commit, or runs on the caller's thread. Keep one test that goes through
 * the publisher; a workflow test that already waits for the effect counts, even if it never names the listener.
 *
 * Same shared @IntegrationTest as the other full-application tests: one cached context.
 */
@IntegrationTest
@Sql("/sql/products.sql")   // after @IntegrationTest's reset; products.sql: P-1 "Arc lamp", price 12.50, stock 10
class OrderFollowUpTest {

    @Autowired
    OrderService orders;

    @Autowired
    StockReleaseJob stockRelease;

    @Autowired
    JdbcClient jdbc;

    @Test
    void reservesTheStockAfterTheOrderCommits() {
        // The @TransactionalEventListener(phase = AFTER_COMMIT) on OrderPlaced reserves the stock.
        String orderId = orders.place(new PlaceOrder("P-1", 3)).id();

        await().atMost(Duration.ofSeconds(5)).untilAsserted(() ->
                assertThat(reserved(orderId)).isEqualTo(3));
    }

    @Test
    void sendsTheReceiptInTheBackground() {
        // OrderService.place calls the @Async ReceiptSender, which records the receipt it sent.
        String orderId = orders.place(new PlaceOrder("P-1", 1)).id();

        await().atMost(Duration.ofSeconds(5)).untilAsserted(() ->
                assertThat(jdbc.sql("select count(*) from receipts where order_id = ?").param(orderId)
                        .query(Integer.class).single()).isEqualTo(1));
    }

    @Test
    void theNightlyJobReleasesStockOfUnpaidOrders() {
        String orderId = orders.place(new PlaceOrder("P-1", 2)).id();
        await().atMost(Duration.ofSeconds(5)).until(() -> reserved(orderId) == 2);
        jdbc.sql("update orders set placed_at = placed_at - interval '2 days' where id = ?").param(orderId).update();

        // Call the job's method, not the schedule: waiting for a cron proves the cron, and slows every run.
        // The schedule itself is configuration; BuildSetupTests checks the scheduler has threads for every job.
        stockRelease.releaseUnpaid();

        assertThat(reserved(orderId)).isZero();
    }

    private int reserved(String orderId) {
        return jdbc.sql("select coalesce(sum(quantity), 0) from stock_reservations where order_id = ?")
                .param(orderId).query(Integer.class).single();
    }
}

// With Spring Modulith, a module test can drive the same flow through Scenario. It publishes or calls, then waits for
// an event or a state change with Awaitility's default limit (10 seconds) unless andWaitAtMost(...) sets one:
//
// @ApplicationModuleTest
// class OrderModuleTests {
//
//     @Test
//     void placingAnOrderAnnouncesIt(Scenario scenario, @Autowired OrderService orders) {
//         scenario.stimulate(() -> orders.place(new PlaceOrder("P-1", 3)))
//                 .andWaitAtMost(Duration.ofSeconds(5))
//                 .andWaitForEventOfType(OrderPlaced.class)
//                 .matchingMappedValue(OrderPlaced::productCode, "P-1")
//                 .toArrive();
//     }
// }
