package example.pickup;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.simple.JdbcClient;

@SpringBootTest
@ResourceLock("pickup")
class DispatchTests {
    @Autowired Dispatch dispatch;
    @Autowired LocalCarrier carrier;

    @BeforeEach
    void reset(@Autowired JdbcClient db) {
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
