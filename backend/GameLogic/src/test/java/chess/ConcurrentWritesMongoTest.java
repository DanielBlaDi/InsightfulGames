package chess;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.List;
import java.util.UUID;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.boot.data.mongodb.test.autoconfigure.DataMongoTest;

import chess.matches.Match;

/** P2: dos operaciones simultáneas sobre la misma partida nunca se pisan. Cada caso se repite para forzar la carrera. */
@DataMongoTest
@EnabledIfEnvironmentVariable(named = "MONGO_TEST_URL", matches = "mongodb://.+")
class ConcurrentWritesMongoTest extends MongoHttpTestSupport {
	private static final int ROUNDS = 40;

	private static long accepted(List<Integer> statuses) {
		return statuses.stream().filter(status -> status == 200).count();
	}

	@Test
	void onlyOneOfTwoSimultaneousMovesIsAccepted() throws Exception {
		for (int round = 0; round < ROUNDS; round++) {
			Match match = inProgress(UUID.randomUUID().toString());
			String path = "/" + match.getGameId() + "/moves";

			List<Integer> statuses = together(
				() -> send(path, "{\"uci\":\"e2e4\",\"expectedVersion\":0}").getStatus(),
				() -> send(path, "{\"uci\":\"d2d4\",\"expectedVersion\":0}").getStatus());

			assertEquals(1, accepted(statuses), "ronda " + round + ": " + statuses);
			assertTrue(statuses.contains(409));
			assertEquals(1, stored(match).getMovements().size());
			assertEquals(1, stored(match).getVersion());
		}
	}

	@Test
	void onlyOneOfTwoRivalsJoins() throws Exception {
		for (int round = 0; round < ROUNDS; round++) {
			Match match = repository.save(waiting(UUID.randomUUID().toString()));
			String path = "/" + match.getGameId() + "/join";

			List<Integer> statuses = together(
				() -> send(path, "{\"userId\":\"" + BLACK + "\"}").getStatus(),
				() -> send(path, "{\"userId\":\"" + UUID.randomUUID() + "\"}").getStatus());

			assertEquals(1, accepted(statuses), "ronda " + round + ": " + statuses);
			assertEquals(2, stored(match).getParticipants().size());
		}
	}

	/** Ambas son válidas en cualquier orden: ninguna respuesta 200 puede perderse. */
	@Test
	void resignationIsNeverLostToASimultaneousMove() throws Exception {
		for (int round = 0; round < ROUNDS; round++) {
			Match match = inProgress(UUID.randomUUID().toString());

			List<Integer> statuses = together(
				() -> send("/" + match.getGameId() + "/moves", "{\"uci\":\"e2e4\",\"expectedVersion\":0}").getStatus(),
				() -> send("/" + match.getGameId() + "/resign", "{\"side\":\"black\"}").getStatus());

			Match end = stored(match);
			assertEquals(200, statuses.get(1), "ronda " + round);
			assertEquals("surrender", end.getEndReason(), "ronda " + round + ": " + statuses);
			assertEquals(statuses.get(0) == 200 ? 1 : 0, end.getMovements().size(), "ronda " + round + ": " + statuses);
			assertEquals(accepted(statuses), end.getVersion());
		}
	}

	/** Gateway (rendirse, tablas), hub (abandono) y Timeout Worker terminan la partida a la vez: gana uno solo. */
	@Test
	void aGameFinishesExactlyOnce() throws Exception {
		for (int round = 0; round < ROUNDS; round++) {
			Match match = inProgress(UUID.randomUUID().toString());
			clockExpired(match);
			set(match, "drawOffer", "white");
			String path = "/" + match.getGameId();

			List<Integer> statuses = together(
				() -> send(path + "/resign", "{\"side\":\"white\"}").getStatus(),
				() -> send(path + "/abandon", "{\"side\":\"black\"}").getStatus(),
				() -> send(path + "/draw/accept", "{\"side\":\"black\"}").getStatus(),
				() -> send(path + "/timeout", "{\"expectedVersion\":0}").getStatus());

			assertEquals(1, accepted(statuses), "ronda " + round + ": " + statuses);
			assertEquals(1, stored(match).getVersion());
		}
	}

	@Test
	void twoSimultaneousDrawOffersLeaveOnlyOne() throws Exception {
		for (int round = 0; round < ROUNDS; round++) {
			Match match = inProgress(UUID.randomUUID().toString());
			String path = "/" + match.getGameId() + "/draw/offer";

			List<Integer> statuses = together(
				() -> send(path, "{\"side\":\"white\"}").getStatus(),
				() -> send(path, "{\"side\":\"black\"}").getStatus());

			assertEquals(1, accepted(statuses), "ronda " + round + ": " + statuses);
			assertEquals(statuses.get(0) == 200 ? "white" : "black", stored(match).getDrawOffer());
		}
	}

	/** El hub decidió el abandono con la versión 0, pero el jugador volvió y movió antes. */
	@Test
	void abandonWithAnOldVersionIsRejected() throws Exception {
		Match match = inProgress(UUID.randomUUID().toString());
		assertEquals(200, send("/" + match.getGameId() + "/moves", "{\"uci\":\"e2e4\",\"expectedVersion\":0}").getStatus());

		assertEquals(409, send("/" + match.getGameId() + "/abandon", "{\"side\":\"white\",\"expectedVersion\":0}").getStatus());

		assertEquals("in_progress", stored(match).getStatus());
	}
}
