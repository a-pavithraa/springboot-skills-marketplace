package example.pickup;

import java.io.IOException;
import java.time.Clock;
import java.util.UUID;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;

@Service
class Dispatch {
    private final JdbcClient db;
    private final Carrier carrier;
    private final Clock clock;

    Dispatch(JdbcClient db, Carrier carrier, Clock clock) {
        this.db = db;
        this.carrier = carrier;
        this.clock = clock;
    }

    void accept(String intent) {
        db.sql("insert into pickup (intent) values (?)").param(intent).update();
    }

    boolean confirmed(String intent) {
        return db.sql("select status = 'CONFIRMED' from pickup where intent = ?")
                .param(intent).query(Boolean.class).single();
    }

    // A worker runs one tick at a time. Each SQL statement commits independently.
    void tick() {
        long now = clock.millis();
        db.sql("""
                select intent from pickup where status <> 'CONFIRMED'
                order by sequence_no fetch first row only
                """)
                .query(String.class).optional().ifPresent(intent -> deliver(intent, now));
    }

    private void deliver(String intent, long now) {
        long deadline = now + 60_000;
        int claimed = db.sql("""
                update pickup set claim_until = ?
                where intent = ? and status <> 'CONFIRMED' and (claim_until is null or claim_until <= ?)
                """)
                .params(deadline, intent, now).update();
        if (claimed == 0) {
            return;
        }
        try {
            if (!carrier.recent().contains(intent)) {
                carrier.book(intent, UUID.randomUUID().toString());
            }
        } catch (IOException lostReply) {
            db.sql("update pickup set status = 'RETRY' where intent = ?").param(intent).update();
            return;
        }
        db.sql("update pickup set status = 'CONFIRMED' where intent = ?").param(intent).update();
    }
}
