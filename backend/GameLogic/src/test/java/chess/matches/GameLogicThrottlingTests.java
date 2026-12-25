package chess.matches;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.clearInvocations;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.verifyNoMoreInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.ConfigDataApplicationContextInitializer;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import chess.exceptions.ExceptionWithNamedCodeAdvice;
import io.github.resilience4j.ratelimiter.RateLimiterConfig;
import io.github.resilience4j.ratelimiter.RequestNotPermitted;
import io.github.resilience4j.ratelimiter.internal.AtomicRateLimiter;

class GameLogicThrottlingTests {
    private static final String PATH = "/internal/logic/games";
    private static final String USER = "3f2b8c1e-5a47-4d0e-9b6a-1c2d3e4f5a6b";
    private static final String MATCH_ID = "7c0e0b9e-1111-4222-8333-444455556666";
    private static final String LOCAL_BODY = """
        {"mode":"local","timeControl":null,"visibility":"private",
         "participants":[{"userId":"%s","color":"white"},{"userId":"%s","color":"black"}]}
        """.formatted(USER, USER);

    private final AtomicLong now = new AtomicLong();
    private final MatchRepository repository = mock(MatchRepository.class);
    private final RabbitPublisher publisher = mock(RabbitPublisher.class);
    private final GameLogicThrottling throttling = throttling(true);
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        mvc = MockMvcBuilders.standaloneSetup(new MatchController(repository, new MatchAssembler(), publisher, throttling))
            .setControllerAdvice(new ExceptionWithNamedCodeAdvice())
            .build();
    }

    private GameLogicThrottling throttling(boolean enabled) {
        return new GameLogicThrottling(enabled, limiter("matchCreationThrottling", 30), limiter("movementThrottling", 10));
    }

    private AtomicRateLimiter limiter(String name, int seconds) {
        return new AtomicRateLimiter(name, RateLimiterConfig.custom()
            .limitForPeriod(10)
            .limitRefreshPeriod(Duration.ofSeconds(seconds))
            .timeoutDuration(Duration.ZERO)
            .build(), now::get);
    }

    @Test
    void creationExhaustsAndRenewsWithoutWritingOnRejection() throws Exception {
        when(repository.save(any(Match.class))).thenAnswer(invocation -> invocation.getArgument(0));
        for (int i = 0; i < 10; i++) {
            submit(PATH, LOCAL_BODY).andExpect(status().isCreated());
        }

        clearInvocations(repository, publisher);
        rejected(submit(PATH, LOCAL_BODY));
        now.set(Duration.ofSeconds(29).toNanos());
        rejected(submit(PATH, LOCAL_BODY));
        verifyNoInteractions(repository, publisher);

        now.set(Duration.ofSeconds(30).toNanos());
        submit(PATH, LOCAL_BODY).andExpect(status().isCreated());
    }

    @Test
    void movesAndDrawOffersShareQuotaAndRejectionDoesNotChangeEitherGame() throws Exception {
        Match first = storedLocalMatch();
        Match second = storedLocalMatch();
        when(repository.replaceIfUnchanged(any(Match.class), any(Match.Revision.class))).thenReturn(true);
        String[] moves = {"e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "g8f6", "d2d3", "f8c5", "c2c3"};

        for (String uci : moves) {
            move(first, uci).andExpect(status().isOk());
        }
        offerDraw(first).andExpect(status().isOk());
        long firstVersion = first.getVersion();
        long secondVersion = second.getVersion();

        clearInvocations(repository, publisher);
        rejected(move(first, "d7d6"));
        rejected(offerDraw(second));
        now.set(Duration.ofSeconds(5).toNanos());
        rejected(move(first, "d7d6"));
        verifyNoInteractions(repository, publisher);
        assertEquals(firstVersion, first.getVersion());
        assertEquals(9, first.getMovements().size());
        assertEquals(secondVersion, second.getVersion());
        assertNull(second.getDrawOffer());

        now.set(Duration.ofSeconds(10).toNanos());
        move(first, "d7d6").andExpect(status().isOk());
        assertEquals(10, first.getMovements().size());
    }

    @Test
    void committedIdempotentCreationIsReturnedEvenWhenTheCreationQuotaIsEmpty() throws Exception {
        for (int i = 0; i < 10; i++) {
            throttling.admitCreation();
        }
        Match existing = new Match("multiplayer", new TimeControl(10), "private", null, MATCH_ID, "key", "fingerprint",
            List.of(new Participant(USER, "white")));
        when(repository.findByCreationKey("key")).thenReturn(Optional.of(existing));

        submit(PATH, """
            {"mode":"multiplayer","timeControl":{"minutes":10},"visibility":"private","matchId":"%s",
             "participants":[{"userId":"%s","color":"white"}],"creationKey":"key","requestFingerprint":"fingerprint"}
            """.formatted(MATCH_ID, USER))
            .andExpect(status().isOk())
            .andExpect(jsonPath("$.gameId").value(existing.getGameId()));

        verify(repository).findByCreationKey("key");
        verifyNoMoreInteractions(repository);
        verifyNoInteractions(publisher);
    }

    @Test
    void concurrentCallsNeverExceedOneReplicasQuotaInOneCycle() throws Exception {
        CountDownLatch start = new CountDownLatch(1);
        List<Future<Boolean>> results = new ArrayList<>();
        try (var executor = Executors.newFixedThreadPool(16)) {
            for (int i = 0; i < 32; i++) {
                results.add(executor.submit(() -> {
                    start.await();
                    try {
                        throttling.admitMovement();
                        return true;
                    } catch (RequestNotPermitted exhausted) {
                        return false;
                    }
                }));
            }
            start.countDown();
            int admitted = 0;
            for (Future<Boolean> result : results) {
                if (result.get(5, TimeUnit.SECONDS)) {
                    admitted++;
                }
            }
            assertEquals(10, admitted);
        }
        assertThrows(RequestNotPermitted.class, throttling::admitMovement);
        // Una segunda JVM tendría sus propios dos limitadores.
        GameLogicThrottling otherReplica = throttling(true);
        for (int i = 0; i < 10; i++) {
            otherReplica.admitMovement();
            throttling.admitCreation();
        }
        assertThrows(RequestNotPermitted.class, otherReplica::admitMovement);
    }

    @Test
    void disabledDoesNotRejectEitherOperation() {
        GameLogicThrottling disabled = throttling(false);
        for (int i = 0; i < 12; i++) {
            disabled.admitCreation();
            disabled.admitMovement();
        }
    }

    @Test
    void kubernetesEnvironmentVariablesConfigureTheProductionLimiters() {
        new ApplicationContextRunner()
            .withInitializer(new ConfigDataApplicationContextInitializer())
            .withUserConfiguration(GameLogicThrottling.class)
            .withPropertyValues("GAME_LOGIC_THROTTLING_ENABLED=true",
                "GAME_LOGIC_THROTTLING_CREATION_LIMIT=1", "GAME_LOGIC_THROTTLING_CREATION_PERIOD_SECONDS=60",
                "GAME_LOGIC_THROTTLING_MOVEMENT_LIMIT=2", "GAME_LOGIC_THROTTLING_MOVEMENT_PERIOD_SECONDS=60")
            .run(context -> {
                GameLogicThrottling configured = context.getBean(GameLogicThrottling.class);
                configured.admitCreation();
                assertThrows(RequestNotPermitted.class, configured::admitCreation);
                configured.admitMovement();
                configured.admitMovement();
                assertThrows(RequestNotPermitted.class, configured::admitMovement);
            });
    }

    private Match storedLocalMatch() {
        Match match = new Match("local", new TimeControl(10), "private", null, null, null, null,
            List.of(new Participant(USER, "white"), new Participant(USER, "black")));
        match.startClock();
        when(repository.findByGameId(match.getGameId())).thenReturn(Optional.of(match));
        return match;
    }

    private static void rejected(ResultActions action) throws Exception {
        action.andExpect(status().isTooManyRequests())
            .andExpect(jsonPath("$.error.code").value("TOO_MANY_REQUESTS"));
    }

    private ResultActions move(Match match, String uci) throws Exception {
        return submit(PATH + "/" + match.getGameId() + "/moves",
            """
            {"uci":"%s","expectedVersion":%d}
            """.formatted(uci, match.getVersion()));
    }

    private ResultActions offerDraw(Match match) throws Exception {
        return submit(PATH + "/" + match.getGameId() + "/draw/offer", "{\"side\":\"white\"}");
    }

    private ResultActions submit(String path, String body) throws Exception {
        return mvc.perform(post(path).contentType(MediaType.APPLICATION_JSON).content(body));
    }
}
