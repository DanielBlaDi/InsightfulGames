package chess.matches;

import java.time.Duration;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

import io.github.resilience4j.ratelimiter.RateLimiter;
import io.github.resilience4j.ratelimiter.RateLimiterConfig;
import io.github.resilience4j.ratelimiter.RequestNotPermitted;

/** Dos cupos por proceso de Game Logic. Jugadas y ofertas de tablas comparten el segundo. */
@Component
public class GameLogicThrottling {
    private final boolean enabled;
    private final RateLimiter creation;
    private final RateLimiter movement;

    @Autowired
    GameLogicThrottling(
        @Value("${game-logic.throttling.enabled}") boolean enabled,
        @Value("${game-logic.throttling.creation.limit}") int creationLimit,
        @Value("${game-logic.throttling.creation.period-seconds}") long creationSeconds,
        @Value("${game-logic.throttling.movement.limit}") int movementLimit,
        @Value("${game-logic.throttling.movement.period-seconds}") long movementSeconds
    ) {
        this(enabled,
            RateLimiter.of("matchCreationThrottling", config(creationLimit, creationSeconds)),
            RateLimiter.of("movementThrottling", config(movementLimit, movementSeconds)));
    }

    GameLogicThrottling(boolean enabled, RateLimiter creation, RateLimiter movement) {
        this.enabled = enabled;
        this.creation = creation;
        this.movement = movement;
    }

    void admitCreation() {
        admit(creation);
    }

    void admitMovement() {
        admit(movement);
    }

    private void admit(RateLimiter limiter) {
        if (enabled && !limiter.acquirePermission()) {
            throw RequestNotPermitted.createRequestNotPermitted(limiter);
        }
    }

    private static RateLimiterConfig config(int limit, long seconds) {
        return RateLimiterConfig.custom()
            .limitForPeriod(limit)
            .limitRefreshPeriod(Duration.ofSeconds(seconds))
            .timeoutDuration(Duration.ZERO)
            .build();
    }
}
