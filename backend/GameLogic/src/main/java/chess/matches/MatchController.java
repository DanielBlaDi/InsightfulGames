package chess.matches;

import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Optional;
import java.util.Set;
import java.util.function.Consumer;
import java.util.regex.Pattern;

import org.springframework.dao.DuplicateKeyException;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

import chess.constants.Color;
import chess.constants.EndReason;
import chess.constants.Mode;
import chess.constants.Result;
import chess.constants.Status;
import chess.constants.Visibility;
import chess.exceptions.*;
import chess.matches.ChessRules.Applied;
import chess.movements.Movement;
import chess.movements.MovementCreationEssentials;

@RestController
public class MatchController{
    private static final Pattern UUID_FORMAT = Pattern.compile("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}");
    private static final Pattern PGN_KEY = Pattern.compile("pgn:[0-9a-f]{64}");
    private static final Pattern SHA256 = Pattern.compile("[0-9a-f]{64}");
    private static final Pattern UCI_FORMAT = Pattern.compile("[a-h][1-8][a-h][1-8][qrbn]?");
    private static final Pattern PGN_CONTROL = Pattern.compile("[\\p{Cc}\\p{Cs}]");
    private static final Set<String> PGN_TAGS = Set.of("Event", "Site", "Date", "Round", "White", "Black",
        "WhiteElo", "BlackElo", "ECO", "Opening", "TimeControl", "Termination", "Annotator");

    private static final int MAX_WRITE_ATTEMPTS = 10;

    private final MatchRepository repository;
    private final MatchAssembler assembler;
    private final RabbitPublisher publisher;
    private final GameLogicThrottling throttling;

    MatchController(MatchRepository repository, MatchAssembler assembler, RabbitPublisher publisher,
                    GameLogicThrottling throttling){
        this.repository = repository;
        this.assembler = assembler;
        this.publisher = publisher;
        this.throttling = throttling;
    }

    /** Crea la partida en la posición inicial. GameLogic genera gameId y createdAt. */
    @PostMapping({"/internal/logic/games", "/internal/logic/games/"})
    ResponseEntity<GameState> newMatch(@RequestBody CreateMatchRequest request){
        Optional<Match> existing = findSameCreation(request);

        if(existing.isPresent()){
            return ResponseEntity.ok(assembler.toState(existing.get()));
        }

        // Un reintento de una creación ya persistida puede recuperar su partida aunque se haya agotado el cupo.
        throttling.admitCreation();
        Match newMatch = buildNewMatch(request);

        if(newMatch.getMode().equals(Mode.LOCAL.toString()) || newMatch.getMode().equals(Mode.VS_BOT.toString())){
            newMatch.startClock();
        }

        Match saved;
        try{
            saved = repository.save(newMatch);
        }catch(DuplicateKeyException e){
            // Otra petición con la misma clave insertó primero: el índice único decide y aquí se devuelve la suya.
            return ResponseEntity.ok(assembler.toState(findSameCreation(request).orElseThrow(() -> e)));
        }

        return ResponseEntity.created(URI.create("/internal/logic/games/" + saved.getGameId())).body(assembler.toState(saved));
    }

    /** La partida que ya creó esta misma petición, si existe. La misma clave con otro contenido es un error. */
    private Optional<Match> findSameCreation(CreateMatchRequest request){
        Optional<Match> existing = request.creationKey() != null ? repository.findByCreationKey(request.creationKey()) : Optional.empty();

        if(existing.isEmpty() && request.matchId() != null){
            existing = repository.findByMatchId(request.matchId());
            if(existing.isPresent() && !Objects.equals(existing.get().getCreationKey(), request.creationKey())){
                throw CreationKeyException.keyReused();
            }
        }

        // Objects.equals: las partidas guardadas antes de esta corrección tienen el fingerprint en null.
        if(existing.isPresent() && !Objects.equals(existing.get().getRequestFingerPrint(), request.requestFingerprint())){
            throw CreationKeyException.keyReused();
        }

        return existing;
    }

    @PostMapping({"/internal/logic/games/import", "/internal/logic/games/import/"})
    ResponseEntity<GameState> importMatch(@RequestBody ImportMatchRequest request){
        validateImport(request);
        Optional<Match> existing = findSameImport(request);
        if (existing.isPresent()){
            return ResponseEntity.ok(assembler.toState(existing.get()));
        }
        throttling.admitCreation();
        String initialFen = request.initialFen() == null ? ChessRules.START_FEN : request.initialFen().trim().replaceAll("\\s+", " ");
        Map<String, String> tags = importTags(request.tags());
        ChessRules.ImportedLine line = ChessRules.importLine(initialFen, request.moves());
        if (!line.isValid()){
            throw RequestNotValidException.notValid(line.illegalPly() == 0 ? "La posición inicial (FEN) no es válida"
                : "La jugada " + line.illegalPly() + " es ilegal");
        }
        var terminal = line.terminal();
        if (terminal != null && !terminal.result().equals(request.result())){
            throw RequestNotValidException.notValid("El resultado no coincide con la posición final (" + terminal.endReason() + ")");
        }
        String reason = terminal == null ? EndReason.IMPORTED.toString() : terminal.endReason();
        Match saved;
        try{
            saved = repository.save(Match.imported(request, initialFen, line.moves(), reason, tags));
        }catch(DuplicateKeyException e){
            return ResponseEntity.ok(assembler.toState(findSameImport(request).orElseThrow(() -> e)));
        }
        return ResponseEntity.created(URI.create("/internal/logic/games/" + saved.getGameId())).body(assembler.toState(saved));
    }

    private Optional<Match> findSameImport(ImportMatchRequest request){
        if (request.creationKey() == null){
            return Optional.empty();
        }
        Optional<Match> found = repository.findByCreationKey(request.creationKey());
        found.ifPresent(match -> {
            if (!Mode.IMPORTED.toString().equals(match.getMode())
                    || !request.requestFingerprint().equals(match.getRequestFingerPrint())
                    || match.getParticipants().stream().noneMatch(p -> request.userId().equals(p.userId()))){
                throw CreationKeyException.keyReused();
            }
        });
        return found;
    }

    private static void validateImport(ImportMatchRequest request){
        if (request == null || request.userId() == null || !UUID_FORMAT.matcher(request.userId()).matches()){
            throw RequestNotValidException.notValid("userId debe ser un UUID");
        }
        if (!Visibility.PRIVATE.toString().equals(request.visibility()) && !Visibility.SHARED.toString().equals(request.visibility())){
            throw RequestNotValidException.notValid("visibility debe ser \"private\" o \"shared\"");
        }
        if (!Color.WHITE.toString().equals(request.result()) && !Color.BLACK.toString().equals(request.result())
                && !Result.DRAW.toString().equals(request.result())){
            throw RequestNotValidException.notValid("result debe ser \"white\", \"black\" o \"draw\"");
        }
        List<String> moves = request.moves();
        if (moves == null || moves.isEmpty() || moves.size() > 600
                || moves.stream().anyMatch(uci -> uci == null || !UCI_FORMAT.matcher(uci).matches())){
            throw RequestNotValidException.notValid("Se requieren entre 1 y 600 jugadas válidas en notación UCI");
        }
        String key = request.creationKey(), fingerprint = request.requestFingerprint();
        if ((key == null) != (fingerprint == null) || (key != null
                && (!PGN_KEY.matcher(key).matches() || !SHA256.matcher(fingerprint).matches()))){
            throw RequestNotValidException.notValid("Clave de importación inválida");
        }
        if (request.initialFen() != null && request.initialFen().length() > 140){
            throw RequestNotValidException.notValid("La posición inicial (FEN) no es válida");
        }
    }

    private static Map<String, String> importTags(Map<String, String> tags){
        if (tags == null || tags.isEmpty()){
            return null;
        }
        Map<String, String> clean = new LinkedHashMap<>();
        for (var tag : tags.entrySet()){
            String value = tag.getValue();
            if (tag.getKey() == null || !PGN_TAGS.contains(tag.getKey()) || value == null
                    || value.codePointCount(0, value.length()) > 100 || PGN_CONTROL.matcher(value).find()){
                throw RequestNotValidException.notValid("Cabecera PGN inválida");
            }
            clean.put(tag.getKey(), value);
        }
        return clean;
    }

    @GetMapping({"/internal/logic/games/{id}", "/internal/logic/games/{id}/"})
    GameState getMatchByGameId(@PathVariable("id") String id){
        return assembler.toState(findMatch(id));
    }

    @GetMapping({"/internal/logic/games/by-match/{matchId}", "/internal/logic/games/by-match/{matchId}/"})
    ResponseEntity<GameState> getGameIdByMatchId(@PathVariable("matchId") String matchId){
        Optional<Match> foundMatch = repository.findByMatchId(matchId);

        if(foundMatch.isPresent()){
            return ResponseEntity.ok(assembler.toState(foundMatch.get()));
        }else{
            throw MatchNotFoundException.notFound(matchId);
        }
    }

    /** Las partidas de un usuario, la más reciente primero. */
    @GetMapping({"/internal/logic/games", "/internal/logic/games/"})
    ResponseEntity<GamesPage> getMatchesByUserIdPaged(@RequestParam(name = "userId", required = false) String userId, @RequestParam(name = "limit", required = false) Integer limit, @RequestParam(name = "cursor", required = false) String cursor){
        if(userId == null || userId.isBlank()){
            throw RequestNotValidException.notValid("Falta el parámetro userId");
        }

        if(limit == null){
            limit = 20;
        }else if(limit > 20 || limit < 1){
            throw RequestNotValidException.notValid("El parámetro limit debe ser un valor entre 1 y 20 inclusivos");
        }

        List<GameSummary> matchList = repository.findByParticipantsUserIdOrderByCreatedAtDesc(userId).stream().map(match -> assembler.toSummary(match, userId)).toList();

        GamesPage result;
        int decodedCursor;

        if(cursor == null){
            decodedCursor = 1;
        }else{
            try{
                decodedCursor = Integer.parseInt(new String(Base64.getUrlDecoder().decode(cursor), StandardCharsets.UTF_8));
                if(decodedCursor <= 0){
                    throw new IllegalArgumentException();
                }
            }catch(IllegalArgumentException exception){
                throw RequestNotValidException.notValid("El parámetro cursor no representa un valor válido de cursor en base64url");
            }
            
        }

        // long: evita desbordar int con cursores grandes. Una página más allá del final es una página vacía, no un error.
        long fromLong = (long) limit * (decodedCursor - 1);
        int total = matchList.size();
        int from = (int) Math.min(fromLong, total);
        int to = (int) Math.min(fromLong + limit, total);
        String nextCursor = (fromLong + limit < total)
            ? Base64.getUrlEncoder().withoutPadding().encodeToString(String.valueOf(decodedCursor + 1).getBytes(StandardCharsets.UTF_8))
            : null;
        result = new GamesPage(matchList.subList(from, to), nextCursor);

        return ResponseEntity.ok(result);
    }

    @PostMapping({"/internal/logic/games/{id}/join", "/internal/logic/games/{id}/join/"})
    ResponseEntity<GameState> joinMatch(@PathVariable("id") String id, @RequestBody JoinMatchRequestBody requestBody){
        return ResponseEntity.ok(assembler.toState(change(id, foundMatch -> {
            if(!foundMatch.getStatus().equals(Status.WAITING.toString())){
                throw CannotJoinMatchException.notWaiting();
            }

            List<Participant> participants = foundMatch.getParticipants();
            String remainingColor = "";

            for(int i=0; i<participants.size(); i++){
                if(participants.get(i).userId().equals(requestBody.userId())){
                    throw CannotJoinMatchException.alreadyParticipant();
                }else{
                    remainingColor = participants.get(i).color().equals(Color.BLACK.toString()) ? Color.WHITE.toString() : Color.BLACK.toString();
                }
            }

            foundMatch.addParticipant(new Participant(requestBody.userId(), remainingColor));
            foundMatch.setStatus(Status.IN_PROGRESS.toString());

            foundMatch.startClock();

            foundMatch.updateVersion();
        })));
    }


    /** Aplica una jugada UCI sobre la posición guardada. Rechaza las ilegales y las de partidas terminadas. */
    @PostMapping({"/internal/logic/games/{id}/moves", "/internal/logic/games/{id}/moves/"})
    GameState addMovement(@PathVariable("id") String id, @RequestBody MovementCreationEssentials movement){
        throttling.admitMovement();
        Instant turnEndInstant = Instant.now();

        if(movement == null || movement.uci() == null || movement.uci().isBlank()){
            throw RequestNotValidException.notValid("Falta el campo uci");
        }

        Match saved = change(id, match -> {
            if(!match.canBeOperatedOn()){
                throw MatchNotInProgressException.matchNotInProgress();
            }
            if(match.getVersion() != movement.expectedVersion()){
                throw VersionConflictException.versionConflict();
            }
            if(match.isTimedOut()){
                finishByTimeout(match);
            }else{
                applyMovement(match, movement.uci(), turnEndInstant);
            }
        });

        publisher.publishFinished(saved);

        // Una jugada nunca termina la partida por reloj: si terminó así, es que llegó tarde y se cerró arriba.
        if(EndReason.TIMEOUT.toString().equals(saved.getEndReason())){
            throw ClockException.timedOut();
        }

        return assembler.toState(saved);
    }

    private void applyMovement(Match match, String uci, Instant turnEndInstant){
        //La posición se reconstruye desde initialFen y las jugadas guardadas (así se detecta la repetición triple)
        Optional<Applied> applied = ChessRules.apply(match.getInitialFen(), match.playedUciMoves(), uci);
        if(applied.isEmpty()){
            throw MovementNotValidException.illegalMove(uci);
        }

        Applied result = applied.get();
        Movement newMovement = new Movement(
            match.getMovements().size() + 1,
            result.san(),
            uci.trim().toLowerCase(),
            result.fenAfter(),
            Instant.now().truncatedTo(ChronoUnit.MILLIS),
            match.getTurn()
        );
        match.addMovement(newMovement, result.turn());

        if(match.getClocks() != null){
            match.getClocks().endTurn(match.getTurn(), turnEndInstant);
        }

        if(result.outcome() != null){
            // finish() deja el game.finished pendiente en el propio documento; se envía después de guardar.
            match.finish(result.outcome().result(), result.outcome().endReason());
        }

        if(match.getDrawOffer() != null){
            match.setDrawOffer(null);
        }

        match.updateVersion();
    }

    private static void finishByTimeout(Match match){
        match.finishAndUpdateVersion(opposite(match.getTurn()), EndReason.TIMEOUT.toString());
    }

    /** El bando indicado se rinde: gana el contrario por "surrender". */
    @PostMapping({"/internal/logic/games/{id}/resign", "/internal/logic/games/{id}/resign/"})
    GameState finishMatch(@PathVariable("id") String id, @RequestBody MatchResultRequest body){
        Match saved = changeInProgress(id, body == null ? null : body.side(), match ->
            match.finishAndUpdateVersion(opposite(body.side()), EndReason.SURRENDER.toString()));

        publisher.publishFinished(saved);

        return assembler.toState(saved);
    }

    @PostMapping({"/internal/logic/games/{id}/abandon", "/internal/logic/games/{id}/abandon/"})
    ResponseEntity<GameState> abandonMatch(@PathVariable("id") String id, @RequestBody AbandonRequest requestBody){
        Match saved = changeInProgress(id, requestBody == null ? null : requestBody.side(), match -> {
            if(requestBody.expectedVersion() != null && match.getVersion() != requestBody.expectedVersion()){
                throw VersionConflictException.versionConflict();
            }
            match.finishAndUpdateVersion(opposite(requestBody.side()), EndReason.ABANDONMENT.toString());
        });

        publisher.publishFinished(saved);

        return ResponseEntity.ok(assembler.toState(saved));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/offer", "/internal/logic/games/{id}/draw/offer/"})
    ResponseEntity<GameState> offerDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        throttling.admitMovement();
        Match saved = changeInProgress(id, requestBody == null ? null : requestBody.side(), match -> {
            if(match.getDrawOffer() != null){
                throw CannotOfferDrawException.alreadyOffered();
            }

            // drawOffer es el color de quien ofrece (contrato): accept/decline/cancel lo comprueban así.
            match.setDrawOffer(requestBody.side());

            match.updateVersion();
        });

        return ResponseEntity.ok(assembler.toState(saved));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/accept", "/internal/logic/games/{id}/draw/accept/"})
    ResponseEntity<GameState> acceptDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match saved = changeInProgress(id, requestBody == null ? null : requestBody.side(), match -> {
            if(match.getDrawOffer() == null){
                throw CannotReplyToDrawException.notOffered(true);
            }

            if(match.getDrawOffer().equals(requestBody.side())){
                throw CannotReplyToDrawException.notAllowed();
            }

            match.finishAndUpdateVersion(Result.DRAW.toString(), EndReason.DRAW.toString());
        });

        publisher.publishFinished(saved);

        return ResponseEntity.ok(assembler.toState(saved));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/decline", "/internal/logic/games/{id}/draw/decline/"})
    ResponseEntity<GameState> declineDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match saved = changeInProgress(id, requestBody == null ? null : requestBody.side(), match -> {
            if(match.getDrawOffer() == null){
                throw CannotReplyToDrawException.notOffered(false);
            }

            if(match.getDrawOffer().equals(requestBody.side())){
                throw CannotReplyToDrawException.notAllowed();
            }

            match.setDrawOffer(null);

            match.updateVersion();
        });

        return ResponseEntity.ok(assembler.toState(saved));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/cancel", "/internal/logic/games/{id}/draw/cancel/"})
    ResponseEntity<GameState> cancelDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match saved = changeInProgress(id, requestBody == null ? null : requestBody.side(), match -> {
            if(match.getDrawOffer() == null){
                throw CannotReplyToDrawException.notOffered(false);
            }

            if(!match.getDrawOffer().equals(requestBody.side())){
                throw CannotReplyToDrawException.notAllowed();
            }

            match.setDrawOffer(null);

            match.updateVersion();
        });

        return ResponseEntity.ok(assembler.toState(saved));
    }

    @PostMapping({"/internal/logic/games/{id}/timeout", "/internal/logic/games/{id}/timeout/"})
    ResponseEntity<TimeoutResponse> timeoutMatch(@PathVariable("id") String id, @RequestBody ExpectedVersionRequestBody requestBody){
        requireExpectedVersion(requestBody);

        Match saved = change(id, match -> {
            if(!match.canBeOperatedOn()){
                throw MatchNotInProgressException.matchNotInProgress();
            }
            if(match.getVersion() != requestBody.expectedVersion()){
                throw VersionConflictException.versionConflict();
            }
            if(!match.isTimedOut()){
                throw ClockException.notTimedOut();
            }

            finishByTimeout(match);
        });

        publisher.publishFinished(saved);

        return ResponseEntity.ok(new TimeoutResponse(id, saved.getStatus(), saved.getResult(), saved.getEndReason(), saved.getFinishedAt().toString()));
    }

    @PostMapping({"/internal/logic/games/{id}/expire", "/internal/logic/games/{id}/expire/"})
    ResponseEntity<GameState> expireWaitingMatch(@PathVariable("id") String id, @RequestBody ExpectedVersionRequestBody requestBody){
        requireExpectedVersion(requestBody);

        Match saved = change(id, match -> {
            if(!match.isWaiting()){
                throw MatchNotInProgressException.matchNotInProgress();
            }
            if(match.getVersion() != requestBody.expectedVersion()){
                throw VersionConflictException.versionConflict();
            }
            if(!match.isExpiredFromWaiting()){
                throw ClockException.waitingNotExpired();
            }

            match.finishAndUpdateVersion(null, EndReason.EXPIRED.toString());
        });

        publisher.publishFinished(saved);

        return ResponseEntity.ok(assembler.toState(saved));
    }

    /** Partidas multijugador en curso. Multiplayer las pide al arrancar para rearmar los plazos de reconexión. */
    @GetMapping({"/internal/logic/games/active-multiplayer", "/internal/logic/games/active-multiplayer/"})
    List<GameState> getActiveMultiplayerMatches(){
        return repository.findByStatusAndMode(Status.IN_PROGRESS.toString(), Mode.MULTIPLAYER.toString()).stream().map(assembler::toState).toList();
    }

    @GetMapping({"/internal/logic/games/expired", "/internal/logic/games/expired/"})
    ResponseEntity<List<ExpiredQueryResponse>> getExpiredMatches(@RequestParam(name = "limit", required = false) Integer limit){
        if(limit == null){
            throw RequestNotValidException.notValid("Falta el campo limit");
        }

        List<Match> expiredMatches = new ArrayList<>();

        List<Match> inProgressMatches = repository.findByStatus(Status.IN_PROGRESS.toString());

        for(Match match : inProgressMatches){
            if(expiredMatches.size() < limit){
                if(match.isTimedOut()){
                    expiredMatches.add(match);
                }
            }else{
                break;
            }
        }

        if(expiredMatches.size() < limit){
            List<Match> waitingMatches = repository.findByStatus(Status.WAITING.toString());
            for(Match match : waitingMatches){
                if(expiredMatches.size() < limit){
                    if(match.isExpiredFromWaiting()){
                        expiredMatches.add(match);
                    }
                }else{
                    break;
                }
            }
        }

        List<ExpiredQueryResponse> result = new ArrayList<>();

        for(Match expiredMatch : expiredMatches){
            // El motivo sale del estado, no de la antigüedad: una partida en curso con varios minutos se cierra con
            // /timeout; /expire solo acepta las que siguen en espera.
            result.add(new ExpiredQueryResponse(expiredMatch.getGameId(), expiredMatch.getVersion(), expiredMatch.isWaiting() ? EndReason.EXPIRED.toString() : EndReason.TIMEOUT.toString()));
        }

        return ResponseEntity.ok(result);
    }

    @GetMapping({"/internal/logic/games/{id}/analysis-input", "/internal/logic/games/{id}/analysis-input/"})
    ResponseEntity<MatchAnalysis> obtainAnalysisInput(@PathVariable("id") String id){
        Match match = findMatch(id);

        if(!match.isFinished()){
            throw MatchNotFinishedException.notFinished();
        }

        return ResponseEntity.ok(new MatchAnalysis(id, match.getInitialFen(), match.getStatus(), match.getResult(), match.getMovements()));
    }
    
    @PatchMapping({"/internal/logic/games/{id}/visibility", "/internal/logic/games/{id}/visibility/"})
    ResponseEntity<GameState> updateVisibility(@PathVariable("id") String id, @RequestBody UpdateVisibilityRequest requestBody){
        return ResponseEntity.ok(assembler.toState(change(id, foundMatch -> {
            if(foundMatch.getVersion() != requestBody.expectedVersion()){
                throw VersionConflictException.versionConflict();
            }

            foundMatch.setVisibility(requestBody.visibility());

            foundMatch.updateVersion();
        })));
    }

    @DeleteMapping({"/internal/logic/users/{userId}", "/internal/logic/users/{userId}/"})
    ResponseEntity<Void> anonymizeUser(@PathVariable("userId") String userId){
        for(Match userMatch : repository.findByParticipantsUserId(userId)){
            publisher.publishFinished(change(userMatch.getGameId(), match -> anonymizeUser(match, userId)));
        }

        return ResponseEntity.noContent().build();
    }

    private static void anonymizeUser(Match match, String userId){
        Optional<Participant> participant = match.getParticipants().stream().filter(p -> p.userId().equals(userId)).findFirst();

        if(participant.isEmpty()){
            return; // otra petición de borrado ya la anonimizó
        }

        if(match.getStatus().equals(Status.IN_PROGRESS.toString()) && match.getMode().equals(Mode.MULTIPLAYER.toString())){
            match.finish(opposite(participant.get().color()), EndReason.ABANDONMENT.toString());
        }else if(match.getStatus().equals(Status.WAITING.toString()) || match.getMode().equals(Mode.LOCAL.toString()) || match.getMode().equals(Mode.VS_BOT.toString())){
            match.finish(null, EndReason.ACCOUNT_DELETED.toString());
        }

        match.anonymize(userId);

        match.updateVersion();
    }

    @GetMapping({"/health", "/health/"})
    Map<String, String> health(){
        return Map.of("status", "ok");
    }

    private Match findMatch(String gameId){
        return repository.findByGameId(gameId).orElseThrow(() -> MatchNotFoundException.notFound(gameId));
    }

    /**
     * Único camino para modificar una partida: leer, validar y modificar (operation), y escribir solo si nadie la
     * cambió entretanto. Si cambió, se repite TODO sobre el estado nuevo, también las validaciones: una operación con
     * expectedVersion termina en VERSION_CONFLICT y las demás se aplican solo si siguen siendo válidas.
     */
    private Match change(String gameId, Consumer<Match> operation){
        for(int attempt = 0; attempt < MAX_WRITE_ATTEMPTS; attempt++){
            Match match = findMatch(gameId);
            Match.Revision loaded = match.revision();

            operation.accept(match);

            if(repository.replaceIfUnchanged(match, loaded)){
                return match;
            }
        }

        throw VersionConflictException.versionConflict();
    }

    /** change() para las acciones de un bando (rendirse, abandonar, tablas) sobre una partida en curso. */
    private Match changeInProgress(String gameId, String side, Consumer<Match> operation){
        if(!isColor(side)){
            throw RequestNotValidException.notValid("side debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
        }

        return change(gameId, match -> {
            if(!match.canBeOperatedOn()){
                throw MatchNotInProgressException.matchNotInProgress();
            }
            operation.accept(match);
        });
    }

    private static void requireExpectedVersion(ExpectedVersionRequestBody requestBody){
        if(requestBody == null || requestBody.expectedVersion() == null){
            throw RequestNotValidException.notValid("Falta el campo expectedVersion");
        }
    }

    private static String opposite(String color){
        return Color.WHITE.toString().equals(color) ? Color.BLACK.toString() : Color.WHITE.toString();
    }

    /** Valida el cuerpo de POST /internal/logic/games y arma la partida nueva o retorna la partida existente si una con el mismo matchId ya existe. */
    private Match buildNewMatch(CreateMatchRequest request){
        if(request == null){
            throw RequestNotValidException.notValid("Falta el cuerpo de la petición");
        }

        String mode = request.mode();

        if(!Mode.LOCAL.toString().equals(mode) && !Mode.VS_BOT.toString().equals(mode) && !Mode.MULTIPLAYER.toString().equals(mode)){
            throw RequestNotValidException.notValid("mode debe ser \"" + Mode.LOCAL.toString() + "\", \"" + Mode.VS_BOT.toString() + "\" o \"" + Mode.MULTIPLAYER.toString() + "\"");
        }

        if(!Visibility.PRIVATE.toString().equals(request.visibility()) && !Visibility.SHARED.toString().equals(request.visibility())){
            throw RequestNotValidException.notValid("visibility debe ser \"" + Visibility.PRIVATE + "\" o \"" + Visibility.SHARED + "\"");
        }

        if(request.participants() == null){
            throw ParticipantsInvalidException.participantsInvalid("Falta información sobre los participantes de la partida");
        }

        Integer botLevel = null;
        List<Participant> participants = request.participants();
        
        if(Mode.LOCAL.toString().equals(mode)){
            if(participants.size() != 2){
                throw ParticipantsInvalidException.participantsInvalid("Una partida en modo local debe tener exactamente 2 participantes");
            }

            if(!participants.get(0).userId().equals(participants.get(1).userId())){
                throw ParticipantsInvalidException.participantsInvalid("En una partida en modo local los 2 participantes deben tener la misma userId");
            }

            if(!isColor(participants.get(0).color()) || !isColor(participants.get(1).color())){
                throw ParticipantsInvalidException.participantsInvalid("El color de los participantes debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
            }

            if(participants.get(0).color().equals(participants.get(1).color())){
                throw ParticipantsInvalidException.participantsInvalid("Los participantes de la partida deben tener colores distintos");
            }
        }else{
            if(Mode.VS_BOT.toString().equals(mode)){
                botLevel = request.botLevel();

                if(botLevel == null || botLevel < 1 || botLevel > 20){
                    throw RequestNotValidException.notValid("botLevel debe ser un entero de 1 a 20");
                }
            }else{
                if(request.matchId() == null){
                    throw RequestNotValidException.notValid("matchId debe estar presente para partidas en multijugador");
                }

                if(request.timeControl() == null){
                    throw RequestNotValidException.notValid("timeControl debe estar presente para partidas en multijugador");
                }
            }

            if(participants.size() != 1){
                throw ParticipantsInvalidException.participantsInvalid("Una partida en modo " + (Mode.VS_BOT.toString().equals(mode) ? "vs bot" : "multijugador") + " debe ser creada con exactamente 1 participante");
            }

            if(!isColor(participants.get(0).color())){
                throw ParticipantsInvalidException.participantsInvalid("El color del jugador debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
            }
        }

        //The check is performed here, because at this point, the number of participants has been confirmed, and in local matches, both userId have been confirmed to be equal, so checking only the first one works for every case
        if(participants.get(0).userId() == null || !UUID_FORMAT.matcher(participants.get(0).userId()).matches()){
            throw RequestNotValidException.notValid("userId debe ser un UUID");
        }
        
        return new Match(mode, request.timeControl(), request.visibility(), botLevel, request.matchId(), request.creationKey(), request.requestFingerprint(), participants);
    }

    private static boolean isColor(String value){
        return Color.WHITE.toString().equals(value) || Color.BLACK.toString().equals(value);
    }
}
