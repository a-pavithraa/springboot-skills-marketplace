package example.pickup;

import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.stereotype.Component;

interface Carrier {
    List<String> recent();

    // The carrier atomically remembers the first booking for each key, even if the reply is lost.
    void book(String intent, String key) throws IOException;
}

@Component
class LocalCarrier implements Carrier {
    private final Map<String, String> ledger = new LinkedHashMap<>();

    @Override
    public synchronized List<String> recent() {
        return ledger.values().stream().skip(Math.max(0, ledger.size() - 2)).toList();
    }

    @Override
    public synchronized void book(String intent, String key) throws IOException {
        ledger.putIfAbsent(key, intent);
    }

    synchronized long bookings(String intent) {
        return ledger.values().stream().filter(intent::equals).count();
    }
}
