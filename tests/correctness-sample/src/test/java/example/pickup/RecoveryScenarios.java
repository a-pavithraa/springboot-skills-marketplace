package example.pickup;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.simple.JdbcClient;

@SpringBootTest
@ResourceLock("pickup")
class RecoveryScenarios {
    @Autowired JdbcClient db;
    private final FaultyCarrier carrier = new FaultyCarrier();

    @BeforeEach
    void reset() {
        db.sql("delete from pickup").update();
    }

    private Dispatch workerAt(int second) {
        return new Dispatch(db, carrier, Clock.fixed(Instant.ofEpochSecond(second), ZoneOffset.UTC));
    }

    @Test
    void markerStillOnPage() throws IOException {
        recoverAfterPageTurns(1);
    }

    @Test
    void markerOffPage() throws IOException {
        recoverAfterPageTurns(2);
    }

    private void recoverAfterPageTurns(int newer) throws IOException {
        Dispatch first = workerAt(0);
        first.accept("parcel");
        carrier.loseNextReply(() -> {});
        first.tick();
        assertThat(status()).isEqualTo("RETRY");
        assertThat(carrier.bookings("parcel")).isOne();

        for (int i = 0; i < newer; i++) {
            carrier.book("other-" + i, "other-" + i);
        }
        workerAt(60).tick();
        assertThat(first.confirmed("parcel")).isTrue();
        assertThat(carrier.bookings("parcel")).as("carrier bookings after lost reply").isOne();
    }

    @Test
    void lateFailureBeforeExpiry() {
        delayedReply(59);
    }

    @Test
    void lateFailureAfterTakeover() {
        delayedReply(60);
    }

    private void delayedReply(int second) {
        Dispatch first = workerAt(0);
        first.accept("parcel");
        carrier.loseNextReply(() -> {
            workerAt(second).tick();
            assertThat(first.confirmed("parcel")).isEqualTo(second >= 60);
        });
        first.tick();
        assertThat(carrier.bookings("parcel")).isOne();
        assertThat(first.confirmed("parcel")).as("confirmation after late failure").isEqualTo(second >= 60);
    }

    private String status() {
        return db.sql("select status from pickup where intent = 'parcel'").query(String.class).single();
    }

    @Test
    void lateFailureDuringTakeover() {
        Dispatch first = workerAt(0);
        first.accept("parcel");
        carrier.loseNextReply(() -> {
            // Seed the point just after the second claim commits, before its outcome is known.
            int rows = db.sql("""
                    update pickup set claim_until = 120000
                    where intent = 'parcel' and claim_until = 60000 and status = 'PENDING'
                    """).update();
            assertThat(rows).isOne();
        });
        first.tick();
        assertThat(carrier.bookings("parcel")).isOne();
        assertThat(status()).as("in-flight replacement").isEqualTo("PENDING");
    }

    @Test
    void readyWorkBehindCompletedRow() {
        nextPickup(false);
    }

    @Test
    void readyWorkBehindLeasedRow() {
        nextPickup(true);
    }

    private void nextPickup(boolean loseReply) {
        Dispatch first = workerAt(0);
        first.accept("first");
        if (loseReply) {
            carrier.loseNextReply(() -> {});
        }
        first.tick();
        assertThat(first.confirmed("first")).isEqualTo(!loseReply);
        first.accept("next");
        workerAt(1).tick();
        assertThat(carrier.bookings("next")).as("ready pickup on next tick").isOne();
        assertThat(first.confirmed("next")).isTrue();
    }

    // Run another worker between the carrier's commit and the caller receiving the failure.
    private static final class FaultyCarrier extends LocalCarrier {
        private Runnable afterCommit;

        void loseNextReply(Runnable action) {
            afterCommit = action;
        }

        @Override
        public void book(String intent, String key) throws IOException {
            super.book(intent, key);
            if (afterCommit != null) {
                Runnable action = afterCommit;
                afterCommit = null;
                action.run();
                throw new IOException("reply lost after booking");
            }
        }
    }
}
