package chess.matches;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.TreeMap;
import java.util.Map;

import com.github.bhlangonijr.chesslib.Board;
import com.github.bhlangonijr.chesslib.Piece;
import com.github.bhlangonijr.chesslib.Side;
import com.github.bhlangonijr.chesslib.move.Move;
import com.github.bhlangonijr.chesslib.move.MoveList;

import chess.constants.Color;
import chess.constants.EndReason;
import chess.constants.Result;

/**
 * Reglas de ajedrez. Clase sin Spring, para poder probarla sola.
 * Toda la posición se reconstruye desde el FEN inicial y las jugadas guardadas,
 * así que la repetición triple de posición sí se detecta.
 */
public final class ChessRules{
    public static final String START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

    public record Outcome(String result, String endReason){}

    /** outcome es null si la partida continúa. */
    public record Applied(String san, String fenAfter, String turn, Outcome outcome){}

    private ChessRules(){}

    public static String colorOf(Side side){
        return side == Side.WHITE ? Color.WHITE.toString() : Color.BLACK.toString();
    }

    /** Casilla de origen -> casillas de destino legales (todo en minúsculas, ordenado). */
    public static Map<String, List<String>> legalMoves(String fen){
        Board board = new Board();
        board.loadFromFen(fen);

        Map<String, Set<String>> grouped = new TreeMap<>();
        for(Move move : board.legalMoves()){
            grouped.computeIfAbsent(move.getFrom().toString().toLowerCase(), k -> new LinkedHashSet<>())
                .add(move.getTo().toString().toLowerCase());
        }

        Map<String, List<String>> result = new TreeMap<>();
        for(Map.Entry<String, Set<String>> entry : grouped.entrySet()){
            List<String> destinations = new ArrayList<>(entry.getValue());
            destinations.sort(String::compareTo);
            result.put(entry.getKey(), destinations);
        }
        return result;
    }

    /**
     * Aplica una jugada UCI a la partida que empezó en initialFen y en la que ya se jugaron previousUci.
     * Devuelve null si la jugada es ilegal o está mal escrita.
     */
    public static Optional<Applied> apply(String initialFen, List<String> previousUci, String uci){
        Board board = replay(initialFen, previousUci);

        Optional<Move> found = findLegal(board, uci);
        if(found.isEmpty()){
            return Optional.empty();
        }
        Move move = found.get();

        MoveList sanList = new MoveList(board.getFen());
        sanList.add(move);
        String san = sanList.toSanArray()[0];

        board.doMove(move);

        Outcome outcome = null;
        if(board.isMated()){
            //Quien tiene el turno es quien quedó en jaque mate
            outcome = new Outcome(board.getSideToMove() == Side.WHITE ? Color.BLACK.toString() : Color.WHITE.toString(), EndReason.CHECKMATE.toString());
        }else if(board.isStaleMate()){
            outcome = new Outcome(Result.DRAW.toString(), EndReason.STALEMATE.toString());
        }else if(board.isDraw()){
            //Material insuficiente, regla de 50 jugadas o repetición triple
            outcome = new Outcome(Result.DRAW.toString(), Result.DRAW.toString());
        }

        return Optional.of(new Applied(san, board.getFen(), colorOf(board.getSideToMove()), outcome));
    }

    /**
     * Resultado de reproducir una partida importada.
     * moves: cada jugada aplicada (outcome siempre null); terminal: jaque mate o ahogado en la posición
     * final, o null; illegalPly: null si todo fue legal, 0 si el FEN inicial no es válido, o el número de
     * media jugada (desde 1) que no es legal.
     */
    public record ImportedLine(List<Applied> moves, Outcome terminal, Integer illegalPly){
        public boolean isValid(){
            return illegalPly == null;
        }
    }

    /**
     * Reproduce una partida completa desde initialFen (importación de PGN) validando cada jugada.
     * Solo el jaque mate y el ahogado cierran la partida: la repetición triple, la regla de 50 jugadas y el
     * material insuficiente no la cortan aquí, porque en una partida real los jugadores pueden seguir (las
     * tablas se reclaman) y el resultado lo da el PGN.
     */
    public static ImportedLine importLine(String initialFen, List<String> uciMoves){
        Board board = new Board();
        String[] fields = initialFen == null ? new String[0] : initialFen.trim().split("\\s+");
        if(fields.length != 6 || !(fields[1].equals("w") || fields[1].equals("b"))){
            return new ImportedLine(List.of(), null, 0);
        }
        try{
            board.loadFromFen(initialFen.trim());
        }catch(RuntimeException e){
            return new ImportedLine(List.of(), null, 0);
        }
        if(Long.bitCount(board.getBitboard(Piece.WHITE_KING)) != 1 || Long.bitCount(board.getBitboard(Piece.BLACK_KING)) != 1){
            return new ImportedLine(List.of(), null, 0);
        }

        List<Applied> applied = new ArrayList<>();
        for(int i = 0; i < uciMoves.size(); i++){
            Optional<Move> found = findLegal(board, uciMoves.get(i));
            if(found.isEmpty()){
                return new ImportedLine(applied, null, i + 1);
            }
            Move move = found.get();

            MoveList sanList = new MoveList(board.getFen());
            sanList.add(move);
            String san = sanList.toSanArray()[0];

            board.doMove(move);
            applied.add(new Applied(san, board.getFen(), colorOf(board.getSideToMove()), null));
        }

        Outcome terminal = null;
        if(board.isMated()){
            terminal = new Outcome(board.getSideToMove() == Side.WHITE ? Color.BLACK.toString() : Color.WHITE.toString(), EndReason.CHECKMATE.toString());
        }else if(board.isStaleMate()){
            terminal = new Outcome(Result.DRAW.toString(), EndReason.STALEMATE.toString());
        }
        return new ImportedLine(applied, terminal, null);
    }

    private static Board replay(String initialFen, List<String> uciMoves){
        Board board = new Board();
        board.loadFromFen(initialFen);
        for(String uci : uciMoves){
            Move move = findLegal(board, uci)
                .orElseThrow(() -> new IllegalStateException("La partida guardada tiene una jugada ilegal: " + uci));
            board.doMove(move);
        }
        return board;
    }

    private static Optional<Move> findLegal(Board board, String uci){
        if(uci == null){
            return Optional.empty();
        }
        String wanted = uci.trim().toLowerCase();
        for(Move candidate : board.legalMoves()){
            if(candidate.toString().equals(wanted)){
                return Optional.of(candidate);
            }
        }
        return Optional.empty();
    }
}
