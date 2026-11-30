package {{PACKAGE}}.orders.domain;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.BDDMockito.given;
import static org.mockito.BDDMockito.then;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.mockito.stubbing.Answer;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.TransactionStatus;
import org.springframework.transaction.support.SimpleTransactionStatus;
import org.springframework.transaction.support.TransactionTemplate;

/**
 * Where the transaction starts and ends, relative to a remote call. CodeRulesTests fails a @Transactional method that
 * calls a remote client; this test proves the order the service chose: the remote read runs before the transaction,
 * the write and its audit row run inside it, and it commits once. No Spring context: the service takes a
 * TransactionTemplate, and the test hands it one over RecordingTransactions.
 *
 * Intent, from the requirement:
 * - the carrier is asked before any database connection is held (a slow carrier must not drain the pool)
 * - the booking and its audit row commit together, or not at all
 * - a carrier refusal writes nothing
 */
@ExtendWith(MockitoExtension.class)
class ShipmentServiceTransactionTests {

    @Mock
    CarrierGateway carrier;

    @Mock
    ShipmentRepository shipments;

    @Mock
    AuditTrail audit;

    final RecordingTransactions transactions = new RecordingTransactions();

    @Test
    void asksTheCarrierBeforeTheTransactionAndWritesInsideIt() {
        given(carrier.book(any())).willAnswer(transactions.outside(new Booking("B-1")));
        given(shipments.save(any())).willAnswer(transactions.inside(true));
        given(audit.record(any())).willAnswer(transactions.inside(null));

        new ShipmentService(carrier, shipments, audit, new TransactionTemplate(transactions)).ship("O-1");

        assertThat(transactions.commits()).isOne();
    }

    @Test
    void aRefusalWritesNothing() {
        given(carrier.book(any())).willAnswer(transactions.outside(Booking.REFUSED));

        new ShipmentService(carrier, shipments, audit, new TransactionTemplate(transactions)).ship("O-1");

        assertThat(transactions.commits()).isZero();
        then(shipments).shouldHaveNoInteractions();
        then(audit).shouldHaveNoInteractions();
    }

    /**
     * Knows whether a transaction is open. outside(..) stands in for a remote read and fails inside a transaction;
     * inside(..) stands in for a write and fails outside one. Move it to a shared test package once a second test
     * uses it.
     */
    static final class RecordingTransactions implements PlatformTransactionManager {

        private boolean open;
        private int commits;

        int commits() {
            return commits;
        }

        <T> Answer<T> outside(T value) {
            return call -> {
                assertThat(open).as("%s ran inside a transaction", call.getMethod().getName()).isFalse();
                return value;
            };
        }

        <T> Answer<T> inside(T value) {
            return call -> {
                assertThat(open).as("%s ran outside a transaction", call.getMethod().getName()).isTrue();
                return value;
            };
        }

        @Override
        public TransactionStatus getTransaction(TransactionDefinition definition) {
            open = true;
            return new SimpleTransactionStatus();
        }

        @Override
        public void commit(TransactionStatus status) {
            open = false;
            commits++;
        }

        @Override
        public void rollback(TransactionStatus status) {
            open = false;
        }
    }
}

// Before calling these done: move the carrier call inside the TransactionTemplate, then move the save outside it.
// Each must turn a test red. A service that uses @Transactional instead of a TransactionTemplate can't be tested this
// way without a Spring context; that is a reason to take the template through the constructor.
