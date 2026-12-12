package chess;

import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

import org.junit.jupiter.api.Test;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.http.MediaType;

import chess.constants.Color;
import chess.constants.Mode;
import chess.constants.Visibility;
import chess.matches.CreateMatchRequest;
import chess.matches.Match;
import chess.matches.Participant;
import tools.jackson.databind.ObjectMapper;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest(properties = "spring.data.mongodb.auto-index-creation=false")
@AutoConfigureMockMvc
class ChessApplicationBasicTests extends ChessApplicationTests{
	private static final int MOVEMENT_COUNT_LIMIT = 10;

	/**
	 * Solo comprueba que el contexto se arma. Con auto-index-creation=true (application.properties)
	 * Spring crearía los índices al arrancar y necesitaría un MongoDB en marcha; aquí no hace falta.
	*/
	@Test void contextLoads(){}

	/** Tests that the throttling configuration for match creation is properly working */
	@Test public void matchCreationThrottlingTest() throws Exception{
		when(repository.save(any(Match.class))).thenAnswer(invocation -> invocation.getArgument(0));

		List<Participant> testParticipants = new ArrayList<>(1);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));

		CreateMatchRequest request = new CreateMatchRequest(Mode.VS_BOT.toString(), null, Visibility.SHARED.toString(), 8, null, testParticipants, null, null);

		ObjectMapper objectMapper = new ObjectMapper();

		String requestBody = objectMapper.writeValueAsString(request);

		int currentRequest = 1;
		Instant startTime = Instant.now();

		for(int i=0; i<10; i++){
			this.mockMvc.perform(post("/internal/logic/games").contentType(MediaType.APPLICATION_JSON).content(requestBody))
				.andExpect(status().isCreated()
			);

			System.out.println("Match creation request number " + (currentRequest++) + " accepted " + startTime.until(Instant.now(), ChronoUnit.MILLIS) + "ms after the test started");
		}
		
		this.mockMvc.perform(post("/internal/logic/games").contentType(MediaType.APPLICATION_JSON).content(requestBody))
			.andExpect(status().isTooManyRequests()
		);

		System.out.println("Match creation request number " + (currentRequest++) + " rejected " + startTime.until(Instant.now(), ChronoUnit.MILLIS) + "ms after the test started");
	}

	/** Tests that the throttling configuration for match creation is properly working */
	@Test public void movementThrottlingTest() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		testMatch.startClock();

		when(repository.save(any(Match.class))).thenAnswer(invocation -> invocation.getArgument(0));

		String[] validChessMoves = {"e2e4", "e7e5", "g1f3", "b8c6", "f1c4", "g8f6", "d2d3", "f8c5", "c2c3", "d7d6", "b1d2"};

		int currentRequest = 1;
		Instant startTime = Instant.now();

		for(int i=0; i<MOVEMENT_COUNT_LIMIT; i++){
			postMove(testMatch.getGameId(), validChessMoves[i], i)
				.andExpect(status().isOk());
			System.out.println("Movement request number " + (currentRequest++) + " accepted " + startTime.until(Instant.now(), ChronoUnit.MILLIS) + "ms after the test started");
		}

		postMove(testMatch.getGameId(), validChessMoves[MOVEMENT_COUNT_LIMIT], MOVEMENT_COUNT_LIMIT)
			.andExpect(status().isTooManyRequests());

		System.out.println("Movement request number " + (currentRequest++) + " rejected " + startTime.until(Instant.now(), ChronoUnit.MILLIS) + "ms after the test started");

		TimeUnit.SECONDS.sleep(5);

		postMove(testMatch.getGameId(), validChessMoves[MOVEMENT_COUNT_LIMIT], MOVEMENT_COUNT_LIMIT)
			.andExpect(status().isTooManyRequests());

		System.out.println("Movement request number " + (currentRequest++) + " rejected " + startTime.until(Instant.now(), ChronoUnit.MILLIS) + "ms after the test started");

		TimeUnit.SECONDS.sleep(5);

		postMove(testMatch.getGameId(), validChessMoves[MOVEMENT_COUNT_LIMIT], MOVEMENT_COUNT_LIMIT)
			.andExpect(status().isOk());

		System.out.println("Movement request number " + (currentRequest++) + " accepted " + startTime.until(Instant.now(), ChronoUnit.MILLIS) + "ms after the test started");
	}
}
