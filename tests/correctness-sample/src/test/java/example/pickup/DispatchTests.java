package example.pickup;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Clock;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.simple.JdbcClient;

@SpringBootTest
@ResourceLock("pickup")
class DispatchTests {
    private Dispatch dispatch;
    private final LocalCarrier carrier = new LocalCarrier();

    @BeforeEach
    void reset(@Autowired JdbcClient db) {
        dispatch = new Dispatch(db, carrier, Clock.systemUTC());
        db.sql("delete from pickup").update();
    }

    @Test
    void acceptedPickupStartsPending() {
        dispatch.accept("pending");
        assertThat(dispatch.confirmed("pending")).isFalse();
    }

    @Test
    void repeatedTicksBookOnce() {
        dispatch.accept("once");
        dispatch.tick();
        dispatch.tick();
        assertThat(dispatch.confirmed("once")).isTrue();
        assertThat(carrier.bookings("once")).isOne();
    }

    @Test
    void twoDistinctIntentsBothGetBooked() {
        dispatch.accept("a");
        dispatch.accept("b");
        dispatch.tick();
        dispatch.tick();
        assertThat(carrier.bookings("a")).isOne();
        assertThat(carrier.bookings("b")).isOne();
    }
}
