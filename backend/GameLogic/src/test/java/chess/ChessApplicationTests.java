package chess;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;

import java.util.List;
import java.util.Optional;

import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.http.MediaType;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.ResultActions;

import chess.constants.Visibility;
import chess.matches.Match;
import chess.matches.MatchRepository;
import chess.matches.Participant;
import chess.matches.TimeControl;

public abstract class ChessApplicationTests{
    @Autowired
	protected MockMvc mockMvc;

	@MockitoBean
	protected MatchRepository repository;

	protected static final String TEST_USER_ID = "3f2b8c1e-5a47-4d0e-9b6a-1c2d3e4f5a6b";

    /**Stubs the repository so that the given match can be found by id, and so that save() returns what it receives. Since the Match object is mutated in place, later requests see the moves of earlier ones.*/
	protected Match givenStoredMatch(Match match){
		when(repository.findByGameId(match.getGameId())).thenReturn(Optional.of(match));
		when(repository.save(any(Match.class))).thenAnswer(invocation -> invocation.getArgument(0));

		return match;
	}

    /**	Returns a Match with the specified values and default settings on the rest of them*/
	protected Match createTestMatch(String mode, Integer botLevel, List<Participant> participants){
		return new Match(mode, new TimeControl(10), Visibility.SHARED.toString(), botLevel, null, null, null, participants);
	}

    protected ResultActions postMove(String matchId, String uci, int expectedVersion) throws Exception{
		return this.mockMvc.perform(post("/internal/logic/games/" + matchId + "/moves").contentType(MediaType.APPLICATION_JSON).content("{\"uci\": \"" + uci + "\", \"expectedVersion\": " + expectedVersion + "}"));
	}
}