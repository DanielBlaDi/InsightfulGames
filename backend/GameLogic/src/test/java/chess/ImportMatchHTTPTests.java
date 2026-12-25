package chess;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.util.Optional;

import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.http.MediaType;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.springframework.test.web.servlet.MockMvc;

import chess.matches.GameLogicThrottling;
import chess.matches.Match;
import chess.matches.MatchAssembler;
import chess.matches.MatchController;
import chess.matches.MatchRepository;
import chess.matches.RabbitPublisher;

/** POST /internal/logic/games/import (P4, interoperabilidad PGN). */
@WebMvcTest(MatchController.class)
@Import(GameLogicThrottling.class)
public class ImportMatchHTTPTests {

	@Autowired
	private MockMvc mockMvc;

	@MockitoBean
	private MatchRepository repository;

	@MockitoSpyBean
	private MatchAssembler assembler;

	@MockitoBean
	private RabbitPublisher rabbitPublisher;

	@TestConfiguration
	static class TestConfig {
		@Bean
		public MatchAssembler matchAssembler() {
			return new MatchAssembler();
		}
	}

	private static final String USER_ID = "3f2b8c1e-5a47-4d0e-9b6a-1c2d3e4f5a6b";
	private static final String START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
	private static final String SCHOLAR = "[\"e2e4\",\"e7e5\",\"d1h5\",\"b8c6\",\"f1c4\",\"g8f6\",\"h5f7\"]";

	private static String body(String moves, String result, String extra) {
		return "{\"userId\":\"" + USER_ID + "\",\"visibility\":\"private\",\"initialFen\":\"" + START + "\","
			+ "\"moves\":" + moves + ",\"result\":\"" + result + "\"" + extra + "}";
	}

	private ArgumentCaptor<Match> savingRepository() {
		ArgumentCaptor<Match> saved = ArgumentCaptor.forClass(Match.class);
		when(repository.save(saved.capture())).thenAnswer(invocation -> invocation.getArgument(0));
		return saved;
	}

	@Test
	public void importsFinishedGameWithoutPublishingGameFinished() throws Exception {
		ArgumentCaptor<Match> saved = savingRepository();

		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body(SCHOLAR, "white", ",\"tags\":{\"White\":\"Ana\",\"Black\":\"Beto\"}")))
			.andExpect(status().isCreated())
			.andExpect(jsonPath("$.mode").value("imported"))
			.andExpect(jsonPath("$.status").value("finished"))
			.andExpect(jsonPath("$.result").value("white"))
			.andExpect(jsonPath("$.endReason").value("checkmate"))
			.andExpect(jsonPath("$.participants.length()").value(2))
			.andExpect(jsonPath("$.participants[0].userId").value(USER_ID))
			.andExpect(jsonPath("$.moves.length()").value(7))
			.andExpect(jsonPath("$.moves[6].san").value("Qxf7#"))
			.andExpect(jsonPath("$.moves[6].color").value("white"))
			.andExpect(jsonPath("$.legalMoves").isEmpty())
			.andExpect(jsonPath("$.clocks").doesNotExist())
			.andExpect(jsonPath("$.pgnTags.White").value("Ana"));

		Match match = saved.getValue();
		assertThat(match.getFinishedEventId()).isNull();  // sin outbox: FinishedEventRelay no la toca
		assertThat(match.getFinishedEventPublished()).isNull();
		assertThat(match.getFen()).isEqualTo(match.getMovements().get(6).getFenAfter());
		verifyNoInteractions(rabbitPublisher);
	}

	@Test
	public void resultFromPgnWhenFinalPositionIsNotTerminal() throws Exception {
		savingRepository();

		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body("[\"e2e4\",\"e7e5\"]", "black", "")))
			.andExpect(status().isCreated())
			.andExpect(jsonPath("$.result").value("black"))
			.andExpect(jsonPath("$.endReason").value("imported"))
			.andExpect(jsonPath("$.turn").value("white"))
			.andExpect(jsonPath("$.pgnTags").doesNotExist());
	}

	@Test
	public void threefoldRepetitionDoesNotCutTheImportedGame() throws Exception {
		savingRepository();
		String repeated = "[\"g1f3\",\"g8f6\",\"f3g1\",\"f6g8\",\"g1f3\",\"g8f6\",\"f3g1\",\"f6g8\",\"e2e4\"]";

		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body(repeated, "white", "")))
			.andExpect(status().isCreated())
			.andExpect(jsonPath("$.moves.length()").value(9));
	}

	@Test
	public void customStartingPositionWithBlackToMove() throws Exception {
		savingRepository();
		String fen = "4k3/8/8/8/8/8/4P3/4K3 b - - 0 1";

		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content("{\"userId\":\"" + USER_ID + "\",\"visibility\":\"shared\",\"initialFen\":\"" + fen + "\","
					+ "\"moves\":[\"e8d7\",\"e2e4\"],\"result\":\"draw\"}"))
			.andExpect(status().isCreated())
			.andExpect(jsonPath("$.initialFen").value(fen))
			.andExpect(jsonPath("$.moves[0].color").value("black"))
			.andExpect(jsonPath("$.turn").value("black"))
			.andExpect(jsonPath("$.visibility").value("shared"));
	}

	@Test
	public void illegalMoveIsRejectedAndNothingIsSaved() throws Exception {
		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body("[\"e2e4\",\"e7e5\",\"e1e3\"]", "white", "")))
			.andExpect(status().isBadRequest())
			.andExpect(jsonPath("$.error.code").value("VALIDATION_ERROR"))
			.andExpect(jsonPath("$.error.message").value(org.hamcrest.Matchers.containsString("jugada 3")));
		verify(repository, never()).save(any(Match.class));
	}

	@Test
	public void resultContradictingCheckmateIsRejected() throws Exception {
		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body(SCHOLAR, "draw", "")))
			.andExpect(status().isBadRequest())
			.andExpect(jsonPath("$.error.message").value(org.hamcrest.Matchers.containsString("checkmate")));
		verify(repository, never()).save(any(Match.class));
	}

	@Test
	public void invalidRequestsAreRejected() throws Exception {
		String[] bodies = {
			body("[]", "white", ""),
			body("[\"e2e4\"]", "*", ""),
			body("[\"e4\"]", "white", ""),
			body("[\"e2e4\"]", "white", ",\"tags\":{\"Bad Name\":\"x\"}"),
			body("[\"e2e4\"]", "white", ",\"tags\":{\"White\":\"" + "x".repeat(101) + "\"}"),
			body("[\"e2e4\"]", "white", "").replace(USER_ID, "not-a-uuid"),
			body("[\"e2e4\"]", "white", "").replace("\"private\"", "\"public\""),
			body("[\"e2e4\"]", "white", "").replace(START, "basura"),
		};
		for (String content : bodies) {
			mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON).content(content))
				.andExpect(status().isBadRequest())
				.andExpect(jsonPath("$.error.code").value("VALIDATION_ERROR"));
		}
		verify(repository, never()).save(any(Match.class));
	}

	@Test
	public void tooManyPliesIsRejected() throws Exception {
		StringBuilder moves = new StringBuilder("[");
		String[] cycle = {"g1f3", "g8f6", "f3g1", "f6g8"};
		for (int i = 0; i < 601; i++) {
			moves.append(i == 0 ? "" : ",").append('"').append(cycle[i % 4]).append('"');
		}
		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body(moves.append("]").toString(), "draw", "")))
			.andExpect(status().isBadRequest());
	}

	@Test
	public void importedGameServesAnalysisInput() throws Exception {
		ArgumentCaptor<Match> saved = savingRepository();
		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body(SCHOLAR, "white", "")))
			.andExpect(status().isCreated());
		Match match = saved.getValue();
		when(repository.findByGameId(match.getGameId())).thenReturn(Optional.of(match));

		mockMvc.perform(get("/internal/logic/games/" + match.getGameId() + "/analysis-input"))
			.andExpect(status().isOk())
			.andExpect(jsonPath("$.result").value("white"))
			.andExpect(jsonPath("$.initialFen").value(START))
			.andExpect(jsonPath("$.moves.length()").value(7));
	}

	@Test
	public void movesOnImportedGameAreRejected() throws Exception {
		ArgumentCaptor<Match> saved = savingRepository();
		mockMvc.perform(post("/internal/logic/games/import").contentType(MediaType.APPLICATION_JSON)
				.content(body("[\"e2e4\",\"e7e5\"]", "draw", "")))
			.andExpect(status().isCreated());
		Match match = saved.getValue();
		when(repository.findByGameId(match.getGameId())).thenReturn(Optional.of(match));

		mockMvc.perform(post("/internal/logic/games/" + match.getGameId() + "/moves").contentType(MediaType.APPLICATION_JSON)
				.content("{\"uci\":\"g1f3\",\"expectedVersion\":0}"))
			.andExpect(status().is4xxClientError());
	}
}
