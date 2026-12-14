package chess;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.restdocs.test.autoconfigure.AutoConfigureRestDocs;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.boot.webmvc.test.autoconfigure.WebMvcTest;
import org.springframework.context.annotation.Import;
import org.springframework.context.annotation.Bean;
import org.springframework.http.MediaType;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.context.bean.override.mockito.MockitoSpyBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

import chess.constants.Color;
import chess.constants.EndReason;
import chess.constants.Mode;
import chess.constants.Result;
import chess.constants.Status;
import chess.constants.Visibility;
import chess.exceptions.MatchNotInProgressException;
import chess.matches.CreateMatchRequest;
import chess.matches.Match;
import chess.matches.MatchAssembler;
import chess.matches.MatchController;
import chess.matches.GameLogicThrottling;
import chess.matches.MatchRepository;
import chess.matches.Participant;
import chess.matches.RabbitPublisher;
import chess.matches.TimeControl;
import tools.jackson.databind.ObjectMapper;

import static org.hamcrest.Matchers.containsInAnyOrder;
import static org.hamcrest.Matchers.notNullValue;
import static org.hamcrest.Matchers.nullValue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;
import static org.springframework.restdocs.mockmvc.MockMvcRestDocumentation.document;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Optional;

import static org.springframework.restdocs.payload.PayloadDocumentation.responseFields;
import static org.springframework.restdocs.payload.PayloadDocumentation.fieldWithPath;
import static org.springframework.restdocs.payload.PayloadDocumentation.subsectionWithPath;

@WebMvcTest(MatchController.class)
@Import(GameLogicThrottling.class)
@AutoConfigureRestDocs(outputDir = "build/generated-snippets")
public class ChessApplicationHTTPTests{
	@Autowired
	private MockMvc mockMvc;

	@MockitoBean
	private MatchRepository repository;

	@MockitoSpyBean
	private MatchAssembler assembler;

	@MockitoBean
	private RabbitPublisher rabbitPublisher;

	@TestConfiguration
    static class TestConfig{
        @Bean
        public MatchAssembler matchAssembler(){
            return new MatchAssembler();
        }
    }

	private static final String TEST_USER_ID = "3f2b8c1e-5a47-4d0e-9b6a-1c2d3e4f5a6b";
	private static final String INITIAL_BOARD_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
	private static final String FEN_AFTER_E4 = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1";

	/**Stubs the repository so that the given match can be found by id, and so that conditional writes succeed. Since the Match object is mutated in place, later requests see the moves of earlier ones.*/
	private Match givenStoredMatch(Match match){
		when(repository.findByGameId(match.getGameId())).thenReturn(Optional.of(match));
		when(repository.replaceIfUnchanged(any(Match.class), any())).thenReturn(true);

		return match;
	}

	private ResultActions postMove(String matchId, String uci, int expectedVersion) throws Exception{
		return this.mockMvc.perform(post("/internal/logic/games/" + matchId + "/moves").contentType(MediaType.APPLICATION_JSON).content("{\"uci\": \"" + uci + "\", \"expectedVersion\": " + expectedVersion + "}"));
	}

	/**	Returns a Match with the specified values and default settings on the rest of them*/
	private Match createTestMatch(String mode, Integer botLevel, List<Participant> participants){
		return new Match(mode, new TimeControl(10), Visibility.SHARED.toString(), botLevel, null, null, null, participants);
	}

	/**Test for the function newMatch(@RequestBody CreateMatchRequest request)*/
	@Test public void shouldReturnNewMatch() throws Exception{
		when(repository.save(any(Match.class))).thenAnswer(invocation -> invocation.getArgument(0));

		List<Participant> testParticipants = new ArrayList<>(1);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));

		CreateMatchRequest request = new CreateMatchRequest(Mode.VS_BOT.toString(), null, Visibility.SHARED.toString(), 8, null, testParticipants, null, null);

		ObjectMapper objectMapper = new ObjectMapper();

		String requestBody = objectMapper.writeValueAsString(request);

		this.mockMvc.perform(post("/internal/logic/games").contentType(MediaType.APPLICATION_JSON).content(requestBody))
			.andExpect(status().isCreated())
			.andExpect(jsonPath("$.gameId", notNullValue()))
			.andExpect(jsonPath("$.status").value(Status.IN_PROGRESS.toString()))
			.andExpect(jsonPath("$.turn").value(Color.WHITE.toString()))
			.andExpect(jsonPath("$.fen").value(INITIAL_BOARD_FEN))
			.andExpect(jsonPath("$.legalMoves.e2", containsInAnyOrder("e3", "e4")))
			.andDo(
				document(
					"createMatch",
					responseFields(
						fieldWithPath("gameId").description("The identifier (a UUID v4 as a String) for the created match. Generated by Game Logic."),
						fieldWithPath("mode").description(Mode.allPossibleModes()),
						fieldWithPath("visibility").description("Whether the match is visible by others outside of the participants of it: " + Visibility.allPossibleVisibilities()),
						fieldWithPath("matchId").description("The identifier of a multiplayer match. Null in any other mode"),
						subsectionWithPath("participants").description("A list with the ids and colors of the participants in this match"),
						fieldWithPath("botLevel").description("The level of the bot, from 1 to 20. Only present on \"" + Mode.VS_BOT.toString() + "\" matches, Null on \"" + Mode.LOCAL.toString() + "\" matches."),
						subsectionWithPath("timeControl").description("The initial time available for this match."),
						subsectionWithPath("clocks").description("A description of the time remaining for each participant in matches with a timer"),
						fieldWithPath("status").description("String that describes the status of the match. Takes one of " + Status.size() + " values: " + Status.allPossibleStatuses()),
						fieldWithPath("turn").description("The color that has to move next. Takes one of " + Color.size() + " possible values: " + Color.allPossibleColors()),
						fieldWithPath("fen").description("The FEN representation of the current position of the board."),
						fieldWithPath("initialFen").description("The FEN representation of the initial position of the board."),
						subsectionWithPath("legalMoves").description("Map from an origin square to the list of destination squares that are legal for the piece on it. Empty if the match is finished. For a promotion, the destination square is listed only once, and the client must add the letter of the piece (for example \"e7e8q\")."),
						fieldWithPath("moves").description("A list of the moves that have been made during this match. Each one has the fields ply, san, uci, fenAfter and timestamp."),
						fieldWithPath("drawOffer").description("The color of the participant who asked for a draw: " + Color.allPossibleColors() + " | null if no one asked for a draw"),
						fieldWithPath("version").description("The numbered version of this Match, it increases whenever the Match is modified in any way."),
						fieldWithPath("result").description("String that describes the end result of this match. Takes one of " + (Result.size() + 1) + " values: " + Result.allPossibleResults() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("endReason").description("String that describes the reason for the end result of this match. Takes one of " + (EndReason.size()+1) + " values: " + EndReason.allPossibleEndReasons() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("createdAt").description("The date and time in which this match started, in ISO 8601 UTC."),
						fieldWithPath("finishedAt").description("The date and time in which this match ended, in ISO 8601 UTC. Null in the case that the match hasn't ended.")
					)
				)
			);
	}

	/**Test for the function newMatch(@RequestBody CreateMatchRequest request) on a local match*/
	@Test public void shouldLeaveBotFieldsEmptyOnLocalMatch() throws Exception{
		when(repository.save(any(Match.class))).thenAnswer(invocation -> invocation.getArgument(0));

		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		CreateMatchRequest request = new CreateMatchRequest(Mode.LOCAL.toString(), null, Visibility.SHARED.toString(), null, null, testParticipants, null, null);

		ObjectMapper objectMapper = new ObjectMapper();

		String requestBody = objectMapper.writeValueAsString(request);

		this.mockMvc.perform(post("/internal/logic/games").contentType(MediaType.APPLICATION_JSON).content(requestBody))
			.andExpect(status().isCreated())
			.andExpect(jsonPath("$.mode").value(Mode.LOCAL.toString()))
			.andExpect(jsonPath("$.botLevel").value(nullValue()));
	}

	/**Test for the function getMatchByGameId(@PathVariable String id)*/
	@Test public void shouldReturnExistingMatch() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		this.mockMvc.perform(get("/internal/logic/games/" + testMatch.getGameId())).andExpect(status().isOk())
			.andExpect(jsonPath("$.gameId").value(testMatch.getGameId()))
			.andExpect(jsonPath("$.status").value(Status.IN_PROGRESS.toString()))
			.andExpect(jsonPath("$.moves").isEmpty())
			.andDo(
				document(
					"obtainMatchById",
					responseFields(
						fieldWithPath("gameId").description("The identifier for the requested match, the same that was used on the GET request."),
						fieldWithPath("mode").description(Mode.allPossibleModes()),
						fieldWithPath("visibility").description("Whether the match is visible by others outside of the participants of it: " + Visibility.allPossibleVisibilities()),
						fieldWithPath("matchId").description("The identifier of a multiplayer match. Null in any other mode"),
						subsectionWithPath("participants").description("A list with the ids and colors of the participants in this match"),
						fieldWithPath("botLevel").description("The level of the bot, from 1 to 20. Only present on \"" + Mode.VS_BOT.toString() + "\" matches, Null on other types of matches."),
						subsectionWithPath("timeControl").description("The initial time available for this match."),
						subsectionWithPath("clocks").description("A description of the time remaining for each participant in matches with a timer"),
						fieldWithPath("status").description("String that describes the status of the match. Takes one of " + Status.size() + " values: " + Status.allPossibleStatuses()),
						fieldWithPath("turn").description("The color that has to move next. Takes one of " + Color.size() + " possible values: " + Color.allPossibleColors()),
						fieldWithPath("fen").description("The FEN representation of the current position of the board."),
						fieldWithPath("initialFen").description("The FEN representation of the initial position of the board."),
						subsectionWithPath("legalMoves").description("Map from an origin square to the list of destination squares that are legal for the piece on it."),
						fieldWithPath("moves").description("A list of the moves that have been made during this match. Each one has the fields ply, san, uci, fenAfter and timestamp."),
						fieldWithPath("drawOffer").description("The color of the participant who asked for a draw: " + Color.allPossibleColors() + " | null if no one asked for a draw"),
						fieldWithPath("version").description("The numbered version of this Match, it increases whenever the Match is modified in any way."),
						fieldWithPath("result").description("String that describes the end result of this match. Takes one of " + (Result.size() + 1) + " values: " + Result.allPossibleResults() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("endReason").description("String that describes the reason for the end result of this match. Takes one of " + (EndReason.size()+1) + " values: " + EndReason.allPossibleEndReasons() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("createdAt").description("The date and time in which this match started."),
						fieldWithPath("finishedAt").description("Null, since the match was only just created.")
					)
				)
			);
	}

	/**Test for the function getMatchByGameId(@PathVariable String id) with an id that doesn't exist*/
	@Test public void shouldReturnNotFoundForMissingMatch() throws Exception{
		when(repository.findByGameId("noExiste")).thenReturn(Optional.empty());

		this.mockMvc.perform(get("/internal/logic/games/noExiste"))
			.andExpect(status().isNotFound())
			.andExpect(jsonPath("$.error.code").value("GAME_NOT_FOUND"))
			.andDo(
				document(
					"obtainMissingMatch",
					responseFields(
						fieldWithPath("error.code").description("Machine-readable code of the error, for this case \"GAME_NOT_FOUND\"."),
						fieldWithPath("error.message").description("Human-readable description of the error.")
					)
				)
			);
	}

	/**Test for the function getMatchesByUserIdPaged(@RequestParam(name = "userId", required = false) String userId, @RequestParam(name = "limit", required = false) Integer limit, @RequestParam(name = "cursor", required = false) Integer cursor)*/
	@Test public void shouldReturnExistingMatchesForGivenUserNoNextCursor() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));
		List<Participant> botTestParticipants = new ArrayList<>(1);
		botTestParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		List<Match> mockMatches = List.of(
			createTestMatch(Mode.LOCAL.toString(), null, testParticipants),
			createTestMatch(Mode.VS_BOT.toString(), 8, botTestParticipants)
		);

		when(repository.findByParticipantsUserIdOrderByCreatedAtDesc(TEST_USER_ID)).thenReturn(mockMatches);

		this.mockMvc.perform(get("/internal/logic/games").param("userId", TEST_USER_ID)).andExpect(status().isOk())
			.andExpect(jsonPath("$.items.length()").value(2))
			.andExpect(jsonPath("$.items[0].gameId").value(mockMatches.get(0).getGameId()))
			.andExpect(jsonPath("$.nextCursor").value(nullValue()))
			.andDo(
				document(
					"obtainMatchesByUserIdNoNextCursor"
				)
			);
	}

	/**Test for the function getMatchesByUserIdPaged(@RequestParam(name = "userId", required = false) String userId, @RequestParam(name = "limit", required = false) Integer limit, @RequestParam(name = "cursor", required = false) Integer cursor)*/
	@Test public void shouldReturnExistingMatchesForGivenUserWithNextCursor() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));
		List<Participant> botTestParticipants = new ArrayList<>(1);
		botTestParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		List<Match> mockMatches = List.of(
			createTestMatch(Mode.LOCAL.toString(), null, testParticipants),
			createTestMatch(Mode.LOCAL.toString(), null, testParticipants),
			createTestMatch(Mode.VS_BOT.toString(), 8, botTestParticipants)
		);

		String encodedNextCursor = Base64.getUrlEncoder().withoutPadding().encodeToString(String.valueOf(2).getBytes(StandardCharsets.UTF_8));

		when(repository.findByParticipantsUserIdOrderByCreatedAtDesc(TEST_USER_ID)).thenReturn(mockMatches);

		this.mockMvc.perform(get("/internal/logic/games").param("userId", TEST_USER_ID).param("limit", "2")).andExpect(status().isOk())
			.andExpect(jsonPath("$.items.length()").value(2))
			.andExpect(jsonPath("$.items[0].gameId").value(mockMatches.get(0).getGameId()))
			.andExpect(jsonPath("$.nextCursor").value(encodedNextCursor))
			.andDo(
				document(
					"obtainMatchesByUserIdWithNextCursor",
					responseFields(
						fieldWithPath("items.[].gameId").description("The identifier for each of the returned matches."),
						fieldWithPath("items.[].mode").description("\"" + Mode.LOCAL.toString() + "\" | \"" + Mode.VS_BOT.toString() + "\""),
						fieldWithPath("items.[].status").description(Status.allPossibleStatuses()),
						fieldWithPath("items.[].result").description("String that describes the end result of this match. Takes one of " + (Result.size() + 1) + " values: " + Result.allPossibleResults() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("items.[].createdAt").description("The date and time in which each of the returned matches started."),
						fieldWithPath("items.[].matchId").description("Identifier of the multiplayer match, null for \"" + Mode.LOCAL.toString() + "\" and \"" + Mode.VS_BOT.toString() + "\".").optional(),
						fieldWithPath("items.[].endReason").description("Why the match ended, null while it hasn't ended.").optional(),
						fieldWithPath("items.[].color").description("Color played by the queried user, null in \"" + Mode.LOCAL.toString() + "\" matches (the user plays both colors).").optional(),
						fieldWithPath("nextCursor").description("The current page number for the query, encoded in base64url, starts on 1, null if there are no more Matches to show")
					)
				)
			);
	}

	/**Test for the function getMatchesByUserIdPaged(@RequestParam(name = "userId", required = false) String userId, @RequestParam(name = "limit", required = false) Integer limit, @RequestParam(name = "cursor", required = false) Integer cursor)*/
	@Test public void shouldReturnExistingMatchesForGivenUserFromPreviousCursor() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));
		List<Participant> botTestParticipants = new ArrayList<>(1);
		botTestParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		List<Match> mockMatches = List.of(
			createTestMatch(Mode.LOCAL.toString(), null, testParticipants),
			createTestMatch(Mode.LOCAL.toString(), null, testParticipants),
			createTestMatch(Mode.VS_BOT.toString(), 8, botTestParticipants)
		);

		String encodedPreviousCursor = Base64.getUrlEncoder().withoutPadding().encodeToString(String.valueOf(2).getBytes(StandardCharsets.UTF_8));

		when(repository.findByParticipantsUserIdOrderByCreatedAtDesc(TEST_USER_ID)).thenReturn(mockMatches);

		this.mockMvc.perform(get("/internal/logic/games").param("userId", TEST_USER_ID).param("limit", "2").param("cursor", encodedPreviousCursor)).andExpect(status().isOk())
			.andExpect(jsonPath("$.items.length()").value(1))
			.andExpect(jsonPath("$.items[0].gameId").value(mockMatches.get(2).getGameId()))
			.andExpect(jsonPath("$.nextCursor").value(nullValue()));
	}

	/**Cada resumen trae lo que el historial necesita: matchId (para abrir el detalle multiplayer),
	 * endReason y el color del usuario consultado (null en partidas locales, donde juega con ambos).*/
	@Test public void shouldReturnSummaryFieldsForHistory() throws Exception{
		String rivalId = "22222222-2222-4222-8222-222222222222";
		Match local = createTestMatch(Mode.LOCAL.toString(), null, List.of(
			new Participant(TEST_USER_ID, Color.WHITE.toString()), new Participant(TEST_USER_ID, Color.BLACK.toString())));
		Match vsBot = createTestMatch(Mode.VS_BOT.toString(), 8, List.of(new Participant(TEST_USER_ID, Color.BLACK.toString())));
		vsBot.finish(Color.WHITE.toString(), EndReason.SURRENDER.toString());
		Match online = new Match(Mode.MULTIPLAYER.toString(), new TimeControl(10), Visibility.PRIVATE.toString(), null,
			"33333333-3333-4333-8333-333333333333", null, null,
			List.of(new Participant(rivalId, Color.WHITE.toString()), new Participant(TEST_USER_ID, Color.BLACK.toString())));
		online.finish(Color.BLACK.toString(), EndReason.CHECKMATE.toString());

		when(repository.findByParticipantsUserIdOrderByCreatedAtDesc(TEST_USER_ID)).thenReturn(List.of(local, vsBot, online));

		this.mockMvc.perform(get("/internal/logic/games").param("userId", TEST_USER_ID)).andExpect(status().isOk())
			.andExpect(jsonPath("$.items[0].matchId").value(nullValue()))
			.andExpect(jsonPath("$.items[0].endReason").value(nullValue()))
			.andExpect(jsonPath("$.items[0].color").value(nullValue()))
			.andExpect(jsonPath("$.items[1].matchId").value(nullValue()))
			.andExpect(jsonPath("$.items[1].endReason").value(EndReason.SURRENDER.toString()))
			.andExpect(jsonPath("$.items[1].color").value(Color.BLACK.toString()))
			.andExpect(jsonPath("$.items[2].matchId").value("33333333-3333-4333-8333-333333333333"))
			.andExpect(jsonPath("$.items[2].endReason").value(EndReason.CHECKMATE.toString()))
			.andExpect(jsonPath("$.items[2].color").value(Color.BLACK.toString()));
	}

	/**Un cursor más allá de la última página devuelve una página vacía (200), no un error 500*/
	@Test public void shouldReturnEmptyPageWhenCursorIsBeyondTheLastPage() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		List<Match> mockMatches = List.of(
			createTestMatch(Mode.LOCAL.toString(), null, testParticipants)
		);

		String farCursor = Base64.getUrlEncoder().withoutPadding().encodeToString(String.valueOf(5).getBytes(StandardCharsets.UTF_8));

		when(repository.findByParticipantsUserIdOrderByCreatedAtDesc(TEST_USER_ID)).thenReturn(mockMatches);

		this.mockMvc.perform(get("/internal/logic/games").param("userId", TEST_USER_ID).param("limit", "2").param("cursor", farCursor)).andExpect(status().isOk())
			.andExpect(jsonPath("$.items.length()").value(0))
			.andExpect(jsonPath("$.nextCursor").value(nullValue()));
	}

	/**Test for the function getMatchesByUserId(@RequestParam String userId) without the userId*/
	@Test public void shouldReturnValidationErrorWhenUserIdIsMissing() throws Exception{
		this.mockMvc.perform(get("/internal/logic/games"))
			.andExpect(status().isBadRequest())
			.andExpect(jsonPath("$.error.code").value("VALIDATION_ERROR"));
	}

	/**Test for the function addMovement(@PathVariable String id, @RequestBody MovementCreationEssentials movement)*/
	@Test public void shouldReturnUpdatedStateAfterValidMove() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		testMatch.startClock();

		postMove(testMatch.getGameId(), "e2e4", 0)
			.andExpect(status().isOk())
			.andExpect(jsonPath("$.fen").value(FEN_AFTER_E4))
			.andExpect(jsonPath("$.turn").value(Color.BLACK.toString()))
			.andExpect(jsonPath("$.status").value(Status.IN_PROGRESS.toString()))
			.andExpect(jsonPath("$.moves.length()").value(1))
			.andExpect(jsonPath("$.moves[0].ply").value(1))
			.andExpect(jsonPath("$.moves[0].san").value("e4"))
			.andExpect(jsonPath("$.moves[0].uci").value("e2e4"))
			.andExpect(jsonPath("$.moves[0].fenAfter").value(FEN_AFTER_E4))
			.andExpect(jsonPath("$.legalMoves.e7", containsInAnyOrder("e6", "e5")))
			.andDo(
				document(
					"updateWithValidMove",
					responseFields(
						fieldWithPath("gameId").description("The identifier of the match, the same that was used on the POST request."),
						fieldWithPath("mode").description(Mode.allPossibleModes()),
						fieldWithPath("visibility").description("Whether the match is visible by others outside of the participants of it: " + Visibility.allPossibleVisibilities()),
						fieldWithPath("matchId").description("The identifier of a multiplayer match. Null in any other mode"),
						subsectionWithPath("participants").description("A list with the ids and colors of the participants in this match"),
						fieldWithPath("botLevel").description("The level of the bot, from 1 to 20. Only present on \"" + Mode.VS_BOT.toString() + "\" matches, Null on other types of matches."),
						subsectionWithPath("timeControl").description("The initial time available for this match."),
						subsectionWithPath("clocks").description("A description of the time remaining for each participant in matches with a timer"),
						fieldWithPath("status").description("String that describes the status of the match. Takes one of " + Status.size() + " values: " + Status.allPossibleStatuses()),
						fieldWithPath("turn").description("The color that has to move next, after performing the specified move."),
						fieldWithPath("fen").description("The FEN representation for the game board after performing the specified move."),
						fieldWithPath("initialFen").description("The FEN representation of the initial position of the board."),
						subsectionWithPath("legalMoves").description("Map from an origin square to the list of destination squares that are legal in the new position."),
						subsectionWithPath("moves").description("A list of the moves that have been made during this match. Each one has the fields ply (the number of the move, starting at 1), san (the move written for the user, for example \"e4\"), uci (for example \"e2e4\"), fenAfter (the board after the move) and timestamp."),
						fieldWithPath("drawOffer").description("The color of the participant who asked for a draw: " + Color.allPossibleColors() + " | null if no one asked for a draw"),
						fieldWithPath("version").description("The numbered version of this Match, it increases whenever the Match is modified in any way."),
						fieldWithPath("result").description("String that describes the end result of this match. Takes one of " + (Result.size() + 1) + " values: " + Result.allPossibleResults() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("endReason").description("String that describes the reason for the end result of this match. Takes one of " + (EndReason.size()+1) + " values: " + EndReason.allPossibleEndReasons() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("createdAt").description("The date and time in which this match started."),
						fieldWithPath("finishedAt").description("Null, since the match hasn't ended.")
					)
				)
			);
	}

	/**Test for the function addMovement(@PathVariable String id, @RequestBody MovementCreationEssentials movement)*/
	@Test public void shouldReturnInvalidMoveAfterIllegalMove() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		postMove(testMatch.getGameId(), "e2e5", 0)
			.andExpect(status().isUnprocessableContent())
			.andExpect(jsonPath("$.error.code").value("INVALID_MOVE"))
			.andDo(
				document(
					"attemptWithInvalidMove",
					responseFields(
						fieldWithPath("error.code").description("Machine-readable code of the error, for this case \"INVALID_MOVE\"."),
						fieldWithPath("error.message").description("Human-readable description of the error.")
					)
				)
			);
	}

	/**Test for the function addMovement(@PathVariable String id, @RequestBody MovementCreationEssentials movement)*/
	@Test public void shouldReturnInvalidMoveAfterMalformedOrWrongTurnMove() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		postMove(testMatch.getGameId(), "hola", 0).andExpect(status().isUnprocessableContent()).andExpect(jsonPath("$.error.code").value("INVALID_MOVE"));
		postMove(testMatch.getGameId(), "e7e5", 0).andExpect(status().isUnprocessableContent()).andExpect(jsonPath("$.error.code").value("INVALID_MOVE"));
	}

	/**Test for the function addMovement(@PathVariable String id, @RequestBody MovementCreationEssentials movement) without the uci field*/
	@Test public void shouldReturnValidationErrorWhenUciIsMissing() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		this.mockMvc.perform(post("/internal/logic/games/" + testMatch.getGameId() + "/moves").contentType(MediaType.APPLICATION_JSON).content("{}"))
			.andExpect(status().isBadRequest())
			.andExpect(jsonPath("$.error.code").value("VALIDATION_ERROR"));
	}

	/**Test for the function addMovement(@PathVariable String id, @RequestBody MovementCreationEssentials movement) on a missing match*/
	@Test public void shouldReturnNotFoundWhenMovingOnMissingMatch() throws Exception{
		when(repository.findByGameId("noExiste")).thenReturn(Optional.empty());

		postMove("noExiste", "e2e4", 0)
			.andExpect(status().isNotFound())
			.andExpect(jsonPath("$.error.code").value("GAME_NOT_FOUND"));
	}

	/**Test for the function addMovement(@PathVariable String id, @RequestBody MovementCreationEssentials movement)*/
	@Test public void shouldReturnGameFinishedAfterMoveOnFinishedMatch() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match finishedMatch = createTestMatch(Mode.LOCAL.toString(), null, testParticipants);
		finishedMatch.finishAndUpdateVersion(Color.WHITE.toString(), EndReason.SURRENDER.toString());
		givenStoredMatch(finishedMatch);

		postMove(finishedMatch.getGameId(), "e2e4", 1)
			.andExpect(status().isConflict())
			.andExpect(jsonPath("$.error.code").value(MatchNotInProgressException.GAME_NOT_IN_PROGRESS))
			.andDo(
				document(
					"attemptMoveOnFinishedMatch",
					responseFields(
						fieldWithPath("error.code").description("Machine-readable code of the error, for this case \"" + MatchNotInProgressException.GAME_NOT_IN_PROGRESS + "\"."),
						fieldWithPath("error.message").description("Human-readable description of the error.")
					)
				)
			);
	}

	/**Test for the function addMovement(@PathVariable String id, @RequestBody MovementCreationEssentials movement), playing the Fool's Mate*/
	@Test public void shouldFinishMatchOnCheckmate() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));
		
		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		testMatch.startClock();

		postMove(testMatch.getGameId(), "f2f3", 0).andExpect(status().isOk());
		postMove(testMatch.getGameId(), "e7e5", 1).andExpect(status().isOk());
		postMove(testMatch.getGameId(), "g2g4", 2).andExpect(status().isOk());

		postMove(testMatch.getGameId(), "d8h4", 3)
			.andExpect(status().isOk())
			.andExpect(jsonPath("$.status").value(Status.FINISHED.toString()))
			.andExpect(jsonPath("$.result").value(Color.BLACK.toString()))
			.andExpect(jsonPath("$.endReason").value(EndReason.CHECKMATE.toString()))
			.andExpect(jsonPath("$.finishedAt", notNullValue()))
			.andExpect(jsonPath("$.legalMoves").isEmpty())
			.andExpect(jsonPath("$.moves.length()").value(4))
			.andExpect(jsonPath("$.moves[3].san").value("Qh4#"))
			.andDo(
				document(
					"finishMatchByCheckmate",
					responseFields(
						fieldWithPath("gameId").description("The identifier of the match."),
						fieldWithPath("mode").description(Mode.allPossibleModes()),
						fieldWithPath("visibility").description("Whether the match is visible by others outside of the participants of it: " + Visibility.allPossibleVisibilities()),
						fieldWithPath("matchId").description("The identifier of a multiplayer match. Null in any other mode"),
						subsectionWithPath("participants").description("A list with the ids and colors of the participants in this match"),
						fieldWithPath("botLevel").description("The level of the bot, from 1 to 20. Only present on \"" + Mode.VS_BOT.toString() + "\" matches, Null on other types of matches."),
						subsectionWithPath("timeControl").description("The initial time available for this match."),
						subsectionWithPath("clocks").description("A description of the time remaining for each participant in matches with a timer."),
						fieldWithPath("status").description("String that describes the status of the match. Takes one of " + Status.size() + " values: " + Status.allPossibleStatuses()),
						fieldWithPath("turn").description("The color that would have to move next. In a checkmate, it is the color that lost."),
						fieldWithPath("fen").description("The FEN representation of the final position of the board."),
						fieldWithPath("initialFen").description("The FEN representation of the initial position of the board."),
						subsectionWithPath("legalMoves").description("Empty, since the match is finished."),
						subsectionWithPath("moves").description("A list of all the moves of the match."),
						fieldWithPath("drawOffer").description("The color of the participant who asked for a draw: " + Color.allPossibleColors() + " | null if no one asked for a draw"),
						fieldWithPath("version").description("The numbered version of this Match, it increases whenever the Match is modified in any way."),
						fieldWithPath("result").description("String that describes the end result of this match. Takes one of " + (Result.size() + 1) + " values: " + Result.allPossibleResults() + " | Null (in the case that the match hasn't ended)"),
						fieldWithPath("endReason").description("The reason the match ended: " + EndReason.allPossibleEndReasons()),
						fieldWithPath("createdAt").description("The date and time in which this match started."),
						fieldWithPath("finishedAt").description("The date and time in which this match ended.")
					)
				)
			);
	}

	/**Test for the function finishMatch(@PathVariable String id, @RequestBody MatchResultRequest body)*/
	@Test public void shouldFinishMatchOnResignation() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		this.mockMvc.perform(post("/internal/logic/games/" + testMatch.getGameId() + "/resign").contentType(MediaType.APPLICATION_JSON).content("{\"side\": \"" + Color.WHITE.toString() + "\"}"))
			.andExpect(status().isOk())
			.andExpect(jsonPath("$.status").value(Status.FINISHED.toString()))
			.andExpect(jsonPath("$.result").value(Color.BLACK.toString()))
			.andExpect(jsonPath("$.endReason").value(EndReason.SURRENDER.toString()))
			.andExpect(jsonPath("$.legalMoves").isEmpty())
			.andDo(document("resignMatch"));
	}

	/**Test for the function finishMatch(@PathVariable String id, @RequestBody MatchResultRequest body) on an already finished match*/
	@Test public void shouldReturnGameFinishedAfterResigningOnFinishedMatch() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));
		
		Match finishedMatch = createTestMatch(Mode.LOCAL.toString(), null, testParticipants);
		finishedMatch.finishAndUpdateVersion(Color.WHITE.toString(), EndReason.SURRENDER.toString());
		givenStoredMatch(finishedMatch);

		this.mockMvc.perform(post("/internal/logic/games/" + finishedMatch.getGameId() + "/resign").contentType(MediaType.APPLICATION_JSON).content("{\"side\": \"" + Color.BLACK.toString() + "\"}"))
			.andExpect(status().isConflict())
			.andExpect(jsonPath("$.error.code").value(MatchNotInProgressException.GAME_NOT_IN_PROGRESS));
	}

	/**Test for the function finishMatch(@PathVariable String id, @RequestBody MatchResultRequest body) with an invalid side*/
	@Test public void shouldReturnValidationErrorOnInvalidSide() throws Exception{
		List<Participant> testParticipants = new ArrayList<>(2);
		testParticipants.add(new Participant(TEST_USER_ID, Color.WHITE.toString()));
		testParticipants.add(new Participant(TEST_USER_ID, Color.BLACK.toString()));

		Match testMatch = givenStoredMatch(createTestMatch(Mode.LOCAL.toString(), null, testParticipants));

		this.mockMvc.perform(post("/internal/logic/games/" + testMatch.getGameId() + "/resign").contentType(MediaType.APPLICATION_JSON).content("{\"side\": \"green\"}"))
			.andExpect(status().isBadRequest())
			.andExpect(jsonPath("$.error.code").value("VALIDATION_ERROR"));
	}

	/**Test for the function health()*/
	@Test public void shouldReportHealth() throws Exception{
		this.mockMvc.perform(get("/health"))
			.andExpect(status().isOk())
			.andExpect(jsonPath("$.status").value("ok"))
			.andDo(document("health"));
	}
}
