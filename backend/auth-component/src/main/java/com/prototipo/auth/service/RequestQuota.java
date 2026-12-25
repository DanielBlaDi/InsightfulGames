package com.prototipo.auth.service;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.stream.Collectors;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Isolation;
import org.springframework.transaction.annotation.Transactional;

@Service
public class RequestQuota {
    private static final int LIMIT = 5;
    private static final long WINDOW_MS = 60_000;

    private final JdbcTemplate jdbc;

    public RequestQuota(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    /** Devuelve 0 si se admite la llamada o los segundos hasta el primer permiso que vence. */
    @Transactional(isolation = Isolation.READ_COMMITTED, timeout = 3)
    public long consume(String userId, String operation) {
        jdbc.update("""
            INSERT INTO auth_request_quota (user_id, operation) VALUES (?, ?)
            ON DUPLICATE KEY UPDATE user_id = user_id
            """, userId, operation);
        String raw = jdbc.queryForObject("""
            SELECT request_times FROM auth_request_quota WHERE user_id = ? AND operation = ? FOR UPDATE
            """, String.class, userId, operation);
        List<Long> requests = raw.isEmpty() ? new ArrayList<>()
            : Arrays.stream(raw.split(",")).map(Long::valueOf).collect(Collectors.toCollection(ArrayList::new));
        long dbNow = now();
        long observed = requests.isEmpty() ? dbNow : Math.max(dbNow, requests.getLast());
        requests.removeIf(time -> time <= observed - WINDOW_MS);
        if (requests.size() >= LIMIT) {
            return Math.ceilDiv(requests.getFirst() + WINDOW_MS - observed, 1_000);
        }
        requests.add(observed);
        String times = requests.stream().map(String::valueOf).collect(Collectors.joining(","));
        jdbc.update("""
            UPDATE auth_request_quota SET request_times = ?, expires_at_ms = ? WHERE user_id = ? AND operation = ?
            """, times, observed + WINDOW_MS, userId, operation);
        return 0;
    }

    @Scheduled(fixedDelay = 60_000, initialDelay = 60_000)
    @Transactional(timeout = 3)
    public void purgeExpired() {
        jdbc.update("DELETE FROM auth_request_quota WHERE expires_at_ms <= ? LIMIT 1000", now());
    }

    private long now() {
        return jdbc.queryForObject("SELECT CURRENT_TIMESTAMP(3)", (row, number) -> row.getTimestamp(1).getTime());
    }
}
