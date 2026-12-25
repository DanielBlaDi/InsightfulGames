package chess.matches;

import java.util.List;
import java.util.Map;

/**
 * Cuerpo de POST /internal/logic/games/import (P4, interoperabilidad PGN). Lo arma el gateway web a partir
 * del PGN: userId sale del JWT, moves van en UCI y result es "white" | "black" | "draw".
 */
public record ImportMatchRequest(
    String userId,
    String visibility,
    String initialFen,
    List<String> moves,
    String result,
    Map<String, String> tags,
    String creationKey,
    String requestFingerprint
){}
