package chess;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Callable;

import org.bson.Document;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.springframework.boot.data.mongodb.test.autoconfigure.DataMongoTest;
import org.springframework.mock.web.MockHttpServletResponse;

import chess.matches.UniqueMatchIndexes;

/** P3: la unicidad de matchId y creationKey la garantiza MongoDB, también al actualizar una base existente. */
@DataMongoTest
@EnabledIfEnvironmentVariable(named = "MONGO_TEST_URL", matches = "mongodb://.+")
class UniqueCreationMongoTest extends MongoHttpTestSupport {

	@BeforeEach
	void indexes() {
		new UniqueMatchIndexes(mongo).afterPropertiesSet();
	}

	private static String body(String matchId, String key, String fingerprint) {
		return "{\"mode\":\"multiplayer\",\"timeControl\":{\"minutes\":10},\"visibility\":\"private\",\"matchId\":\"" + matchId
			+ "\",\"participants\":[{\"userId\":\"" + WHITE + "\",\"color\":\"white\"}],\"creationKey\":"
			+ (key == null ? "null" : "\"" + key + "\"") + ",\"requestFingerprint\":\"" + fingerprint + "\"}";
	}

	private long count() {
		return mongo.getCollection("games").countDocuments();
	}

	private static String gameId(MockHttpServletResponse response) throws Exception {
		return Document.parse(response.getContentAsString()).getString("gameId");
	}

	/** Como el gateway: cada reintento lleva la misma clave y un matchId nuevo. */
	@Test
	@SuppressWarnings("unchecked")
	void simultaneousCreationsWithTheSameKeyLeaveOneGame() throws Exception {
		for (int round = 0; round < 25; round++) {
			repository.deleteAll();
			String key = "key-" + round;
			Callable<MockHttpServletResponse> create = () -> send("", body(UUID.randomUUID().toString(), key, "fp"));

			List<MockHttpServletResponse> responses = together(create, create, create, create, create, create);

			Set<String> ids = new HashSet<>();
			int created = 0;
			for (MockHttpServletResponse response : responses) {
				assertTrue(Set.of(200, 201).contains(response.getStatus()), response.getContentAsString());
				if (response.getStatus() == 201) created++;
				ids.add(gameId(response));
			}
			assertEquals(1, created, "ronda " + round);
			assertEquals(1, ids.size(), "todas reciben la misma partida");
			assertEquals(1, count());
		}
	}

	@Test
	void sameKeyOrMatchIdWithOtherContentIsAConflict() throws Exception {
		String matchId = UUID.randomUUID().toString();
		assertEquals(201, send("", body(matchId, "key", "fp")).getStatus());

		assertEquals(409, send("", body(UUID.randomUUID().toString(), "key", "other")).getStatus());
		assertEquals(409, send("", body(matchId, "another-key", "fp")).getStatus());
		assertEquals(1, count());
	}

	@Test
	void simultaneousPgnImportsLeaveOneFinishedGameAndNoOutboxEvent() throws Exception {
		String body = """
			{"userId":"%s","visibility":"private","moves":["e2e4","e7e5"],"result":"white",
			 "creationKey":"pgn:%s","requestFingerprint":"%s","tags":{"Event":"Prueba"}}
			""".formatted(WHITE, "a".repeat(64), "b".repeat(64));
		Callable<MockHttpServletResponse> create = () -> send("/import", body);
		var responses = together(create, create, create);

		assertEquals(1, responses.stream().filter(r -> r.getStatus() == 201).count());
		assertEquals(2, responses.stream().filter(r -> r.getStatus() == 200).count());
		String saved = gameId(responses.getFirst());
		for (MockHttpServletResponse response : responses) {
			assertEquals(saved, gameId(response));
		}
		var stored = repository.findByGameId(saved).orElseThrow();
		assertEquals("finished", stored.getStatus());
		assertEquals("Prueba", stored.getPgnTags().get("Event"));
		assertNull(stored.getFinishedEventId());
		assertNull(stored.getFinishedEventPublished());
		assertEquals(409, send("/import", body.replace("b".repeat(64), "c".repeat(64))).getStatus());
		assertEquals(1, count());
	}

	@Test
	void gamesWithoutKeyDoNotCompete() {
		repository.save(new chess.matches.Match("local", null, "private", null, null, null, null, new java.util.ArrayList<>()));
		repository.save(new chess.matches.Match("local", null, "private", null, null, null, null, new java.util.ArrayList<>()));
		assertEquals(2, count());
	}

	/** Base creada por la versión anterior: índices no únicos con el nombre del campo. */
	private void previousVersionIndexes() {
		var games = mongo.getCollection("games");
		for (String field : List.of("matchId", "creationKey")) {
			games.dropIndex("uq_" + field);
			games.createIndex(new Document(field, 1), new com.mongodb.client.model.IndexOptions().name(field)
				.partialFilterExpression(new Document(field, new Document("$type", "string"))));
		}
	}

	private Set<String> uniqueIndexes() {
		Set<String> names = new HashSet<>();
		for (Document index : mongo.getCollection("games").listIndexes()) {
			if (Boolean.TRUE.equals(index.getBoolean("unique"))) names.add(index.getString("name"));
		}
		return names;
	}

	@Test
	void severalInstancesUpgradeAnExistingDatabaseAtTheSameTime() throws Exception {
		previousVersionIndexes();
		Callable<Void> start = () -> {
			new UniqueMatchIndexes(mongo).afterPropertiesSet();
			return null;
		};

		together(start, start, start);

		assertEquals(Set.of("uq_matchId", "uq_creationKey"), uniqueIndexes());
	}

	@Test
	void existingDuplicatesStopTheStartupWithoutDeletingAnything() {
		previousVersionIndexes();
		String matchId = UUID.randomUUID().toString();
		String first = repository.save(waiting(matchId)).getGameId();
		repository.save(waiting(matchId));

		var error = assertThrows(IllegalStateException.class, () -> new UniqueMatchIndexes(mongo).afterPropertiesSet());

		assertTrue(error.getMessage().contains(first), error.getMessage());
		assertEquals(2, count());
	}
}
