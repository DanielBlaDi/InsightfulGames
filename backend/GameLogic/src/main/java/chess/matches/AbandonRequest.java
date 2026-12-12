package chess.matches;

/**
 * Cuerpo de POST /internal/logic/games/{id}/abandon: el bando que abandona. expectedVersion es opcional; con él, el
 * abandono solo se aplica si la partida no cambió desde que se decidió (por ejemplo, si el jugador volvió y movió).
 */
public record AbandonRequest(String side, Integer expectedVersion){}
