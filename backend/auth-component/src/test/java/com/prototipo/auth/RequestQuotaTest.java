package com.prototipo.auth;

import com.prototipo.auth.service.RequestQuota;
import com.prototipo.auth.security.JwtService;
import io.jsonwebtoken.Jwts;
import io.jsonwebtoken.security.Keys;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;
import org.springframework.web.context.WebApplicationContext;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.Executors;

import static org.assertj.core.api.Assertions.assertThat;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest
@ActiveProfiles("test")
class RequestQuotaTest {
    @Autowired private WebApplicationContext context;
    @Autowired private JdbcTemplate jdbc;
    @Autowired private RequestQuota quota;
    @Autowired private JwtService jwt;
    @Value("${JWT_SECRET}") private String secret;
    private MockMvc http;

    @DynamicPropertySource
    static void mysql(DynamicPropertyRegistry registry) {
        if (System.getenv("QUOTA_TEST_MYSQL_URL") != null) {
            registry.add("spring.datasource.url", () -> System.getenv("QUOTA_TEST_MYSQL_URL"));
            registry.add("spring.datasource.username", () -> System.getenv("QUOTA_TEST_MYSQL_USER"));
            registry.add("spring.datasource.password", () -> System.getenv("QUOTA_TEST_MYSQL_PASSWORD"));
            registry.add("spring.datasource.driver-class-name", () -> "com.mysql.cj.jdbc.Driver");
        }
    }

    @BeforeEach
    void client() {
        http = MockMvcBuilders.webAppContextSetup(context).build();
    }

    @Test
    void simultaneousAdmissionsShareFiveSlots() throws Exception {
        String token = token(UUID.randomUUID(), Instant.now().plusSeconds(120));
        List<Callable<Integer>> requests = new ArrayList<>();
        for (int i = 0; i < 12; i++) {
            requests.add(() -> http.perform(post("/internal/auth/quota/create-game")
                .header("Authorization", "Bearer " + token)).andReturn().getResponse().getStatus());
        }
        try (var pool = Executors.newFixedThreadPool(12)) {
            List<Integer> statuses = new ArrayList<>();
            for (var result : pool.invokeAll(requests)) {
                statuses.add(result.get());
            }
            assertThat(statuses).containsOnly(204, 429);
            assertThat(statuses.stream().filter(s -> s == 204).count()).isEqualTo(5);
            assertThat(statuses.stream().filter(s -> s == 429).count()).isEqualTo(7);
        }
    }

    @Test
    void windowsExpireIndividuallyAndIgnoreCallerIdentityHeaders() throws Exception {
        UUID user = UUID.randomUUID(), other = UUID.randomUUID();
        String token = token(user, Instant.now().plusSeconds(120));
        for (int i = 0; i < 5; i++) {
            admit("create-game", token, other);
        }
        http.perform(post("/internal/auth/quota/create-game")
                .header("Authorization", "Bearer " + token).header("X-User-Id", other.toString()))
            .andExpect(status().isTooManyRequests())
            .andExpect(header().string("Retry-After", org.hamcrest.Matchers.matchesPattern("[1-9][0-9]?")))
            .andExpect(jsonPath("$.error.code").value("RATE_LIMIT_EXCEEDED"));

        admit("create-game", token(other, Instant.now().plusSeconds(120)), user);
        admit("create-analysis", token, other);
        admit("import-pgn", token, other);

        long now = jdbc.queryForObject("SELECT CURRENT_TIMESTAMP(3)", (row, number) -> row.getTimestamp(1).getTime());
        String active = Long.toString(now);
        jdbc.update("UPDATE auth_request_quota SET request_times = ? WHERE user_id = ? AND operation = ?",
            String.join(",", Long.toString(now - 60_000), active, active, active, active), user.toString(), "create-game");
        admit("create-game", token, other);
        http.perform(post("/internal/auth/quota/create-game").header("Authorization", "Bearer " + token))
            .andExpect(status().isTooManyRequests());

        jdbc.update("UPDATE auth_request_quota SET expires_at_ms = ? WHERE user_id = ? AND operation = ?", now - 1,
            user.toString(), "create-game");
        quota.purgeExpired();
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM auth_request_quota WHERE user_id = ? AND operation = ?",
            Long.class, user.toString(), "create-game")).isZero();
    }

    @Test
    void authenticationIsRequiredAndOperationsAreExplicit() throws Exception {
        UUID user = UUID.randomUUID();
        for (Instant expiration : List.of(Instant.now().minusSeconds(60), Instant.EPOCH)) {
            http.perform(post("/internal/auth/quota/create-game")
                    .header("Authorization", "Bearer " + token(user, expiration)))
                .andExpect(status().isUnauthorized());
        }
        http.perform(post("/internal/auth/quota/create-game").header("X-User-Id", user.toString()))
            .andExpect(status().isUnauthorized());
        http.perform(post("/internal/auth/quota/read-game")
                .header("Authorization", "Bearer " + token(user, Instant.now().plusSeconds(120))))
            .andExpect(status().isBadRequest());
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM auth_request_quota WHERE user_id = ?",
            Long.class, user.toString())).isZero();
    }

    private void admit(String operation, String token, UUID claimed) throws Exception {
        http.perform(post("/internal/auth/quota/{operation}", operation)
                .header("Authorization", "Bearer " + token).header("X-User-Id", claimed.toString()))
            .andExpect(status().isNoContent());
    }

    private String token(UUID user, Instant expiration) {
        var builder = Jwts.builder().subject(user.toString());
        if (!expiration.equals(Instant.EPOCH)) {
            builder.expiration(Date.from(expiration));
        }
        String token = builder.signWith(Keys.hmacShaKeyFor(secret.getBytes(StandardCharsets.UTF_8)), Jwts.SIG.HS256).compact();
        if (expiration.isAfter(Instant.now())) {
            assertThat(jwt.validarToken(token).getSubject()).isEqualTo(user.toString());
        }
        return token;
    }
}
