package chess;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.UUID;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.boot.data.mongodb.test.autoconfigure.DataMongoTest;

import chess.matches.Match;

/** P1: lo que anuncia GET /expired tiene que poder cerrarse con la operación que corresponde a su motivo. */
@DataMongoTest
@EnabledIfEnvironmentVariable(named = "MONGO_TEST_URL", matches = "mongodb://.+")
class ExpirationMongoTest extends MongoHttpTestSupport {

	private static String version(int version) {
		return "{\"expectedVersion\":" + version + "}";
	}

	/** El caso de la auditoría: en curso, con más de 3 minutos de antigüedad y el reloj vencido. */
	@Test
	void oldInProgressGameWithExpiredClockIsAnnouncedAsTimeoutAndCanBeClosed() throws Exception {
		Match match = inProgress(UUID.randomUUID().toString());
		createdMinutesAgo(match, 12);
		clockExpired(match);

		assertTrue(read("/expired?limit=10").contains("\"reason\":\"timeout\""), read("/expired?limit=10"));
		assertEquals(409, send("/" + match.getGameId() + "/expire", version(0)).getStatus());
		assertEquals(200, send("/" + match.getGameId() + "/timeout", version(0)).getStatus());

		assertEquals("timeout", stored(match).getEndReason());
		assertEquals("black", stored(match).getResult());
		assertEquals("[]", read("/expired?limit=10"), "cerrada: no vuelve a anunciarse");
	}

	@Test
	void oldWaitingGameIsAnnouncedAsExpiredAndCanBeClosed() throws Exception {
		Match match = repository.save(waiting(UUID.randomUUID().toString()));
		createdMinutesAgo(match, 5);

		assertTrue(read("/expired?limit=10").contains("\"reason\":\"expired\""));
		assertEquals(200, send("/" + match.getGameId() + "/expire", version(0)).getStatus());

		assertEquals("expired", stored(match).getEndReason());
		assertEquals("[]", read("/expired?limit=10"));
	}

	@Test
	void invalidExpirationsAreRejectedWithoutChangingTheGame() throws Exception {
		Match recent = repository.save(waiting(UUID.randomUUID().toString()));
		Match playing = inProgress(UUID.randomUUID().toString());
		createdMinutesAgo(playing, 12);

		assertEquals("[]", read("/expired?limit=10"), "ni la espera reciente ni la partida con tiempo están vencidas");
		assertTrue(send("/" + recent.getGameId() + "/expire", version(0)).getContentAsString().contains("WAITING_NOT_EXPIRED"));
		assertTrue(send("/" + playing.getGameId() + "/timeout", version(0)).getContentAsString().contains("CLOCK_NOT_EXPIRED"));
		clockExpired(playing);
		assertTrue(send("/" + playing.getGameId() + "/timeout", version(9)).getContentAsString().contains("VERSION_CONFLICT"));

		assertEquals(List.of("waiting", "in_progress"), List.of(stored(recent).getStatus(), stored(playing).getStatus()));
	}
}
