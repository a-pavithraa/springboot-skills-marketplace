package {{PACKAGE}}.booking;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import javax.sql.DataSource;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.annotation.Import;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.jdbc.support.JdbcTransactionManager;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Two instances of the app against one database. Every rule that holds "across the service" (a cap, a rate limit, a
 * claim, a once-only job, a cache invalidated on save) holds per instance until this test says otherwise: a counter in
 * a bean, a ConcurrentHashMap cache or an in-memory limiter passes every single-instance test and breaks on the second
 * replica. CodeRulesTests flags the counters; this test proves the behaviour.
 *
 * The Spring context supplies the migrated schema (TestcontainersConfiguration wires the datasource). Each "instance"
 * is an object graph the test builds by hand over that one DataSource, as production wires it, so the two share
 * nothing but the database and the clock. Test times are far in the future so the context's own scheduled jobs, on the
 * real clock, never touch a test row.
 *
 * Intent, from the requirement:
 * - a venue sells at most its capacity, counted across every instance
 * - a hold one instance released by timeout is taken again once, not once per instance
 */
@SpringBootTest
@Import(TestcontainersConfiguration.class)
class TwoInstancesBookingTests {

    @Autowired
    DataSource dataSource;

    final MutableClock clock = new MutableClock(Instant.parse("2031-01-05T09:00:00Z"));

    /** One instance: the beans production has, built over the shared database. */
    record Instance(BookingService bookings, SeatRepository seats) {}

    Instance instance(SeatRepository seats) {
        var transactions = new TransactionTemplate(new JdbcTransactionManager(dataSource));
        return new Instance(new BookingService(seats, transactions, clock), seats);
    }

    Instance instance() {
        return instance(new SeatRepository(JdbcClient.create(dataSource)));
    }

    /**
     * Forces the race instead of hoping for it: instance A's repository, once it holds the venue row's lock, starts
     * B's booking and waits until B's statement is queued behind the lock before A continues. A count-then-insert
     * without the lock lets both see 2 seats free and sell 4.
     */
    @Test
    void bothInstancesTogetherSellNoMoreThanTheCapacity() throws Exception {
        var db = JdbcClient.create(dataSource);
        var b = instance();
        var bFinished = new CompletableFuture<Integer>();
        var a = instance(new SeatRepository(db) {
            @Override
            int freeSeats(String venue) {
                int free = super.freeSeats(venue);
                CompletableFuture.supplyAsync(() -> b.bookings().book(venue, 2)).whenComplete((sold, failure) ->
                        failure == null ? bFinished.complete(sold) : bFinished.completeExceptionally(failure));
                awaitASessionBlocked(db);
                return free;
            }
        });
        a.seats().createVenue("V-1", 2);

        int soldByA = a.bookings().book("V-1", 2);
        int soldByB = bFinished.get(10, TimeUnit.SECONDS);

        assertThat(soldByA + soldByB).isEqualTo(2);
        assertThat(db.sql("select count(*) from seat where venue = 'V-1'").query(Integer.class).single()).isEqualTo(2);
    }

    @Test
    void aHoldThatTimedOutOnOneInstanceIsTakenAgainOnceByTheOther() {
        Instance a = instance();
        Instance b = instance();
        a.seats().createVenue("V-2", 1);
        a.bookings().hold("V-2", "alice");

        clock.advance(Duration.ofMinutes(10));

        assertThat(b.bookings().hold("V-2", "bob")).isTrue();
        assertThat(a.bookings().hold("V-2", "carol")).isFalse();
    }

    /**
     * Returns once some session of this database waits on a lock, so the caller knows the other instance's statement
     * is queued behind the one it holds. Postgres only; fails after 10 s.
     */
    static void awaitASessionBlocked(JdbcClient db) {
        Instant giveUp = Instant.now().plus(Duration.ofSeconds(10));
        while (db.sql("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
                .query(Integer.class).single() == 0) {
            if (Instant.now().isAfter(giveUp)) {
                throw new AssertionError("No session waited on a lock within 10 s: the other instance never queued "
                        + "behind this one, so the read doesn't lock the row it counts (a plain SELECT instead of "
                        + "SELECT ... FOR UPDATE)");
            }
            try {
                Thread.sleep(10);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new AssertionError(interrupted);
            }
        }
    }

    /** One clock for both instances, moved by the test: the two replicas share wall time. */
    static final class MutableClock extends Clock {

        private Instant now;

        MutableClock(Instant now) {
            this.now = now;
        }

        void advance(Duration duration) {
            now = now.plus(duration);
        }

        @Override
        public Instant instant() {
            return now;
        }

        @Override
        public ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override
        public Clock withZone(ZoneId zone) {
            return this;
        }
    }
}

// Before calling these done: replace the repository's SELECT ... FOR UPDATE on the venue row with a plain SELECT, or
// move the free-seat count into a field of BookingService. Each must turn the capacity test red. If freeSeats() isn't
// a method a subclass can override, make it one: that seam is what lets the test pin the interleaving.
