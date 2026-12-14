package chess.matches;

import java.time.Instant;
import java.util.Optional;

/** Escrituras condicionales sobre "games". La condición se evalúa en MongoDB, así que valen para varios procesos. */
public interface MatchWrites{
    /**
     * Reemplaza la partida solo si en MongoDB sigue como cuando se leyó.
     * @param loaded la revisión tomada justo después de leerla, antes de modificarla
     * @return false si otra operación la cambió entretanto; en ese caso no se escribe nada
     */
    boolean replaceIfUnchanged(Match match, Match.Revision loaded);

    /**
     * Reserva de forma atómica el game.finished pendiente más antiguo: dos instancias nunca reciben el mismo
     * mientras dure la reserva. Si quien lo reservó cae antes de publicarlo, vuelve a estar disponible en claimUntil.
     */
    Optional<Match> claimPendingFinishedEvent(Instant finishedBefore, Instant now, Instant claimUntil);
}
