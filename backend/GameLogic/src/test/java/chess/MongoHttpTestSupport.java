package chess;

import static org.mockito.Mockito.mock;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;

import java.time.Instant;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import org.bson.Document;
import org.junit.jupiter.api.BeforeEach;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.data.mongodb.core.MongoTemplate;
import org.springframework.mock.web.MockHttpServletResponse;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import chess.exceptions.ExceptionWithNamedCodeAdvice;
import chess.matches.GameLogicThrottling;
import chess.matches.Match;
import chess.matches.MatchAssembler;
import chess.matches.MatchController;
import chess.matches.MatchRepository;
import chess.matches.Participant;
import chess.matches.RabbitPublisher;
import chess.matches.TimeControl;

/** Rutas HTTP reales del controlador sobre MongoDB real (MONGO_TEST_URL); solo RabbitMQ es simulado. */
abstract class MongoHttpTestSupport {

	static final String WHITE = "3f2b8c1e-5a47-4d0e-9b6a-1c2d3e4f5a6b";
	static final String BLACK = "4f2b8c1e-5a47-4d0e-9b6a-1c2d3e4f5a6c";
	static final String GAMES = "/internal/logic/games";

	@DynamicPropertySource
	static void mongo(DynamicPropertyRegistry registry) {
		registry.add("spring.mongodb.uri", () -> System.getenv("MONGO_TEST_URL"));
	}

	@Autowired
	MatchRepository repository;

	@Autowired
	MongoTemplate mongo;

	MockMvc http;

	@BeforeEach
	void setUpHttp() throws Exception {
		repository.deleteAll();
		var constructor = MatchController.class.getDeclaredConstructor(MatchRepository.class, MatchAssembler.class,
			RabbitPublisher.class, GameLogicThrottling.class);
		constructor.setAccessible(true);
		http = MockMvcBuilders.standaloneSetup(constructor.newInstance(repository, new MatchAssembler(),
			mock(RabbitPublisher.class), mock(GameLogicThrottling.class)))
			.setControllerAdvice(new ExceptionWithNamedCodeAdvice()).build();
	}

	MockHttpServletResponse send(String path, String body) throws Exception {
		return http.perform(post(GAMES + path).contentType(MediaType.APPLICATION_JSON).content(body)).andReturn().getResponse();
	}

	String read(String path) throws Exception {
		return http.perform(get(GAMES + path)).andReturn().getResponse().getContentAsString();
	}

	static Match waiting(String matchId) {
		return new Match("multiplayer", new TimeControl(10), "private", null, matchId, null, null,
			new ArrayList<>(List.of(new Participant(WHITE, "white"))));
	}

	Match inProgress(String matchId) {
		Match match = waiting(matchId);
		match.addParticipant(new Participant(BLACK, "black"));
		match.setStatus("in_progress");
		match.startClock();
		return repository.save(match);
	}

	void set(Match match, String field, Object value) {
		mongo.getCollection("games").updateOne(new Document("_id", match.getGameId()), new Document("$set", new Document(field, value)));
	}

	void createdMinutesAgo(Match match, int minutes) {
		set(match, "createdAt", Date.from(Instant.now().minusSeconds(60L * minutes)));
	}

	void clockExpired(Match match) {
		set(match, "clocks.deadline", Instant.now().minusSeconds(5).toString());
	}

	Match stored(Match match) {
		return repository.findByGameId(match.getGameId()).orElseThrow();
	}

	/** Lanza todas las tareas a la vez, cada una en su hilo. */
	@SafeVarargs
	static <T> List<T> together(Callable<T>... tasks) throws Exception {
		CyclicBarrier start = new CyclicBarrier(tasks.length);
		ExecutorService pool = Executors.newFixedThreadPool(tasks.length);
		try {
			List<Future<T>> futures = new ArrayList<>();
			for (Callable<T> task : tasks) {
				futures.add(pool.submit(() -> {
					start.await();
					return task.call();
				}));
			}
			List<T> results = new ArrayList<>();
			for (Future<T> future : futures) results.add(future.get());
			return results;
		} finally {
			pool.shutdownNow();
		}
	}
}
