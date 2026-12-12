package worker;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;

import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import worker.TimeoutService.Outcome;

/** Ciclo de cierre contra un Game Logic falso, con un RestClient real. */
class TimeoutServiceTest{

    static final String A = "aaaaaaaa-0000-4000-8000-000000000001";
    static final String B = "bbbbbbbb-0000-4000-8000-000000000002";
    static final String C = "cccccccc-0000-4000-8000-000000000003";

    private FakeGameLogic logic;
    private TimeoutService service;

    @BeforeEach
    void setUp() throws Exception{
        logic = new FakeGameLogic();
        WorkerProperties properties = new WorkerProperties(logic.url() + "/", 1, 25);
        service = new TimeoutService(RestClientConfig.create(properties.gameLogicUrl()), properties,
            new WorkerHealth(properties));
    }

    @AfterEach
    void tearDown(){
        logic.close();
    }

    private static String item(String id, int version, String reason){
        return "{\"gameId\":\"" + id + "\",\"version\":" + version + ",\"reason\":\"" + reason + "\"}";
    }

    @Test
    void queriesExpiredGamesWithTheConfiguredLimitFromGameLogic(){
        service.runCycle();

        FakeGameLogic.Request get = logic.requests.get(0);
        assertEquals("GET", get.method());
        assertEquals("/internal/logic/games/expired", get.path());
        assertEquals("limit=25", get.query());
        assertTrue(logic.posts().isEmpty());
    }

    @Test
    void clockGamesAreTimedOutAndWaitingGamesExpiredWithExpectedVersion(){
        // Vocabulario del contrato (clock, waiting) y el que hoy devuelve Game Logic (timeout, expired)
        logic.expired = new FakeGameLogic.Reply(200, "[" + item(A, 7, "clock") + "," + item(B, 3, "waiting") + ","
            + item(C, 9, "timeout") + "," + item("dddddddd-0000-4000-8000-000000000004", 1, "expired") + "]");

        Map<Outcome, Integer> result = service.runCycle();

        assertEquals(Map.of(Outcome.CLOSED, 4), result);
        List<FakeGameLogic.Request> posts = logic.posts();
        assertEquals("/internal/logic/games/" + A + "/timeout", posts.get(0).path());
        assertEquals("{\"expectedVersion\":7}", posts.get(0).body().replace(" ", ""));
        assertTrue(posts.get(0).contentType().startsWith("application/json"));
        assertEquals("/internal/logic/games/" + B + "/expire", posts.get(1).path());
        assertEquals("{\"expectedVersion\":3}", posts.get(1).body().replace(" ", ""));
        assertEquals("/internal/logic/games/" + C + "/timeout", posts.get(2).path());
        assertEquals("/internal/logic/games/dddddddd-0000-4000-8000-000000000004/expire", posts.get(3).path());
    }

    @Test
    void expectedErrorsAreIgnoredAndOthersDoNotStopTheBatch(){
        logic.expired = new FakeGameLogic.Reply(200, "[" + item(A, 1, "clock") + "," + item(B, 2, "waiting") + ","
            + item(C, 3, "clock") + "," + item("dddddddd-0000-4000-8000-000000000004", 4, "clock") + ","
            + item("eeeeeeee-0000-4000-8000-000000000005", 5, "waiting") + "]");
        logic.replyTo("/internal/logic/games/" + A + "/timeout", 409, "VERSION_CONFLICT");
        logic.replyTo("/internal/logic/games/" + B + "/expire", 422, "WAITING_NOT_EXPIRED");
        logic.replyTo("/internal/logic/games/" + C + "/timeout", 503, "SERVICES_UNAVAILABLE");
        logic.replyTo("/internal/logic/games/dddddddd-0000-4000-8000-000000000004/timeout", 404, "GAME_NOT_FOUND");

        Map<Outcome, Integer> result = service.runCycle();

        assertEquals(Map.of(Outcome.IGNORED, 2, Outcome.FAILED, 1, Outcome.REJECTED, 1, Outcome.CLOSED, 1), result);
        assertEquals(5, logic.posts().size());
    }

    @Test
    void allContractIgnoredCodesAreIgnored(){
        for(String code : TimeoutService.IGNORED_CODES){
            logic.replyTo("/internal/logic/games/" + A + "/timeout", code.equals("VERSION_CONFLICT") ? 409 : 422, code);
            assertEquals(Outcome.IGNORED, service.process(new ExpiredQueryResponse(A, 1, "clock")), code);
        }
    }

    /** Una operación que Game Logic nunca va a aceptar no se repite en cada ciclo ni frena a las demás. */
    @Test
    void aPermanentlyRejectedGameIsRetriedLessAndLessOften(){
        logic.expired = new FakeGameLogic.Reply(200, "[" + item(A, 1, "waiting") + "," + item(B, 1, "clock") + "]");
        logic.replyTo("/internal/logic/games/" + A + "/expire", 409, "GAME_NOT_IN_PROGRESS");

        for(int i = 0; i < 100; i++){
            service.runCycle();
        }

        long attempts = logic.posts().stream().filter(r -> r.path().contains(A)).count();
        assertEquals(6, attempts, "ciclos 1, 3, 7, 15, 31 y 63");
        assertEquals(100, logic.posts().stream().filter(r -> r.path().contains(B)).count());
    }

    @Test
    void aRejectedGameIsRetriedAtOnceWhenItChanges(){
        logic.expired = new FakeGameLogic.Reply(200, "[" + item(A, 1, "waiting") + "]");
        logic.replyTo("/internal/logic/games/" + A + "/expire", 409, "GAME_NOT_IN_PROGRESS");
        assertEquals(Map.of(Outcome.REJECTED, 1), service.runCycle());
        assertEquals(Map.of(Outcome.DEFERRED, 1), service.runCycle());

        logic.expired = new FakeGameLogic.Reply(200, "[" + item(A, 1, "clock") + "]");

        assertEquals(Map.of(Outcome.CLOSED, 1), service.runCycle());
    }

    @Test
    void invalidItemsAndUnknownReasonsAreSkipped(){
        logic.expired = new FakeGameLogic.Reply(200, "[{\"gameId\":null,\"version\":1,\"reason\":\"clock\"},"
            + "{\"gameId\":\"" + A + "\",\"version\":null,\"reason\":\"clock\"}," + item(B, 1, "draw") + ","
            + item(C, 2, "clock") + "]");

        Map<Outcome, Integer> result = service.runCycle();

        assertEquals(Map.of(Outcome.SKIPPED, 3, Outcome.CLOSED, 1), result);
        assertEquals(1, logic.posts().size());
    }

    @Test
    void failingQueryEndsTheCycleWithoutPosts(){
        logic.expired = new FakeGameLogic.Reply(503, "{\"error\":{\"code\":\"SERVICES_UNAVAILABLE\",\"message\":\"m\"}}");
        assertEquals(Map.of(), service.runCycle());

        logic.expired = new FakeGameLogic.Reply(400, "{\"error\":{\"code\":\"VALIDATION_ERROR\",\"message\":\"m\"}}");
        assertEquals(Map.of(), service.runCycle());
        assertTrue(logic.posts().isEmpty());
    }

    @Test
    void unreachableGameLogicDoesNotThrow(){
        logic.close();
        assertEquals(Map.of(), service.runCycle());
        service.periodicallyTimeoutAndExpireMatches(); // el método programado tampoco lanza
    }

    @Test
    void healthGoesStaleWhenTheCycleStopsBeatingAndRecoversOnTheNextBeat(){
        Instant start = Instant.parse("2026-11-03T10:00:00Z");
        MutableClock clock = new MutableClock(start);
        WorkerHealth health = new WorkerHealth(clock, Duration.ofSeconds(60));

        assertTrue(health.isHealthy());
        clock.now = start.plusSeconds(60);
        assertTrue(health.isHealthy());
        clock.now = start.plusSeconds(61);
        assertEquals(false, health.isHealthy());
        health.beat();
        assertTrue(health.isHealthy());
    }

    static final class MutableClock extends Clock{
        Instant now;

        MutableClock(Instant now){
            this.now = now;
        }

        @Override
        public ZoneOffset getZone(){
            return ZoneOffset.UTC;
        }

        @Override
        public Clock withZone(java.time.ZoneId zone){
            return this;
        }

        @Override
        public Instant instant(){
            return now;
        }
    }
}
