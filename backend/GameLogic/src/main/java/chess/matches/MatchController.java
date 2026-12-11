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
import java.util.regex.Pattern;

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
import chess.matches.ChessRules.ImportedLine;
import chess.movements.Movement;
import chess.movements.MovementCreationEssentials;

@RestController
public class MatchController{
    private static final Pattern UUID_FORMAT = Pattern.compile("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}");
    private static final Pattern UCI_FORMAT = Pattern.compile("[a-h][1-8][a-h][1-8][qrbn]?");
    private static final Pattern TAG_NAME = Pattern.compile("[A-Za-z0-9_]{1,40}");
    private static final Pattern CONTROL_CHARS = Pattern.compile("\\p{Cntrl}");
    static final int MAX_IMPORTED_PLIES = 600;
    static final int MAX_TAGS = 20;
    static final int MAX_TAG_LENGTH = 100;

    private final MatchRepository repository;
    private final MatchAssembler assembler;
    private final RabbitPublisher publisher;

    MatchController(MatchRepository repository, MatchAssembler assembler, RabbitPublisher publisher){
        this.repository = repository;
        this.assembler = assembler;
        this.publisher = publisher;
    }

    /** Crea la partida en la posición inicial. GameLogic genera gameId y createdAt. */
    @PostMapping({"/internal/logic/games", "/internal/logic/games/"})
    ResponseEntity<GameState> newMatch(@RequestBody CreateMatchRequest request){
        Match saved = null;
        boolean matchAlreadyExists = false;

        if(request.creationKey() != null){
            Optional<Match> alreadyExistingMatch = repository.findByCreationKey(request.creationKey());

            if(alreadyExistingMatch.isPresent()){
                // Objects.equals: las partidas guardadas antes de esta corrección tienen el fingerprint en null.
                if(Objects.equals(alreadyExistingMatch.get().getRequestFingerPrint(), request.requestFingerprint())){
                    saved = alreadyExistingMatch.get();
                    matchAlreadyExists = true;
                }else{
                    throw CreationKeyException.keyReused();
                }
            }
        }
        
        if(matchAlreadyExists){
            return ResponseEntity.ok(assembler.toState(saved));
        }else{
            Match newMatch = buildNewMatch(request);
            
            if(newMatch.getMode().equals(Mode.LOCAL.toString()) || newMatch.getMode().equals(Mode.VS_BOT.toString())){
                newMatch.startClock();
            }

            saved = repository.save(newMatch);

            return ResponseEntity.created(URI.create("/internal/logic/games/" + saved.getGameId())).body(assembler.toState(saved));
        }
    }

    /**
     * Importa una partida terminada desde PGN (el gateway ya interpretó el texto). Se revalida cada jugada con
     * ChessRules; si la posición final es jaque mate o ahogado, el resultado debe coincidir. La partida se guarda
     * terminada y sin game.finished pendiente: no se publica nada ni cambia las estadísticas.
     */
    @PostMapping({"/internal/logic/games/import", "/internal/logic/games/import/"})
    ResponseEntity<GameState> importMatch(@RequestBody ImportMatchRequest request){
        if(request == null){
            throw RequestNotValidException.notValid("Falta el cuerpo de la petición");
        }
        if(request.userId() == null || !UUID_FORMAT.matcher(request.userId()).matches()){
            throw RequestNotValidException.notValid("userId debe ser un UUID");
        }
        if(!Visibility.PRIVATE.toString().equals(request.visibility()) && !Visibility.SHARED.toString().equals(request.visibility())){
            throw RequestNotValidException.notValid("visibility debe ser \"" + Visibility.PRIVATE + "\" o \"" + Visibility.SHARED + "\"");
        }
        String result = request.result();
        if(!Color.WHITE.toString().equals(result) && !Color.BLACK.toString().equals(result) && !Result.DRAW.toString().equals(result)){
            throw RequestNotValidException.notValid("result debe ser \"white\", \"black\" o \"draw\"");
        }
        List<String> moves = request.moves();
        if(moves == null || moves.isEmpty() || moves.size() > MAX_IMPORTED_PLIES){
            throw RequestNotValidException.notValid("moves debe tener entre 1 y " + MAX_IMPORTED_PLIES + " jugadas");
        }
        for(String uci : moves){
            if(uci == null || !UCI_FORMAT.matcher(uci.trim().toLowerCase()).matches()){
                throw RequestNotValidException.notValid("Las jugadas deben estar en notación UCI");
            }
        }
        String initialFen = request.initialFen() == null ? ChessRules.START_FEN : request.initialFen().trim();
        Map<String, String> tags = validTags(request.tags());

        ImportedLine line = ChessRules.importLine(initialFen, moves);
        if(!line.isValid()){
            if(line.illegalPly() == 0){
                throw RequestNotValidException.notValid("La posición inicial (FEN) no es válida");
            }
            throw RequestNotValidException.notValid("La jugada " + line.illegalPly() + " (" + moves.get(line.illegalPly() - 1) + ") es ilegal");
        }

        String endReason = EndReason.IMPORTED.toString();
        if(line.terminal() != null){
            if(!line.terminal().result().equals(result)){
                throw RequestNotValidException.notValid("El resultado no coincide con la posición final (" + line.terminal().endReason() + ")");
            }
            endReason = line.terminal().endReason();
        }

        Match match = Match.imported(request.userId(), request.visibility(), initialFen, moves, line.moves(), result, endReason, tags);
        Match saved = repository.save(match);

        return ResponseEntity.created(URI.create("/internal/logic/games/" + saved.getGameId())).body(assembler.toState(saved));
    }

    /** Cabeceras del PGN: como mucho MAX_TAGS, nombre alfanumérico y valor sin caracteres de control. */
    private static Map<String, String> validTags(Map<String, String> tags){
        if(tags == null || tags.isEmpty()){
            return null;
        }
        if(tags.size() > MAX_TAGS){
            throw RequestNotValidException.notValid("Demasiadas cabeceras PGN (máximo " + MAX_TAGS + ")");
        }
        Map<String, String> clean = new LinkedHashMap<>();
        for(Map.Entry<String, String> tag : tags.entrySet()){
            String value = tag.getValue();
            if(tag.getKey() == null || !TAG_NAME.matcher(tag.getKey()).matches() || value == null
                || value.codePointCount(0, value.length()) > MAX_TAG_LENGTH ||CONTROL_CHARS.matcher(value).find()){
                throw RequestNotValidException.notValid("Cabecera PGN inválida: " + (tag.getKey() == null ? "" : tag.getKey()));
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
        Match foundMatch = findMatch(id);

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

        repository.save(foundMatch);

        return ResponseEntity.ok(assembler.toState(foundMatch));
    }


    /** Aplica una jugada UCI sobre la posición guardada. Rechaza las ilegales y las de partidas terminadas. */
    @PostMapping({"/internal/logic/games/{id}/moves", "/internal/logic/games/{id}/moves/"})
    GameState addMovement(@PathVariable("id") String id, @RequestBody MovementCreationEssentials movement){
        Match match = findMatch(id);
        Instant turnEndInstant = Instant.now();

        if(movement == null || movement.uci() == null || movement.uci().isBlank()){
            throw RequestNotValidException.notValid("Falta el campo uci");
        }
        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }
        if(match.getVersion() != movement.expectedVersion()){
            throw VersionConflictException.versionConflict();
        }
        if(match.isTimedOut()){
            match.finishAndUpdateVersion(match.getTurn().equals(Color.WHITE.toString()) ? Color.BLACK.toString() : Color.WHITE.toString(), EndReason.TIMEOUT.toString());

            repository.save(match);

            publisher.publishFinished(match);

            throw ClockException.timedOut();
        }

        //La posición se reconstruye desde initialFen y las jugadas guardadas (así se detecta la repetición triple)
        Optional<Applied> applied = ChessRules.apply(match.getInitialFen(), match.playedUciMoves(), movement.uci());
        if(applied.isEmpty()){
            throw MovementNotValidException.illegalMove(movement.uci());
        }

        Applied result = applied.get();
        Movement newMovement = new Movement(
            match.getMovements().size() + 1,
            result.san(),
            movement.uci().trim().toLowerCase(),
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

        Match saved = repository.save(match);
        publisher.publishFinished(saved);

        return assembler.toState(saved);
    }

    /** El bando indicado se rinde: gana el contrario por "surrender". */
    @PostMapping({"/internal/logic/games/{id}/resign", "/internal/logic/games/{id}/resign/"})
    GameState finishMatch(@PathVariable("id") String id, @RequestBody MatchResultRequest body){
        Match match = findMatch(id);

        if(body == null || !isColor(body.side())){
            throw RequestNotValidException.notValid("side debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
        }
        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }

        match.finishAndUpdateVersion(Color.WHITE.toString().equals(body.side()) ? Color.BLACK.toString() : Color.WHITE.toString(), EndReason.SURRENDER.toString());

        repository.save(match);

        publisher.publishFinished(match);

        return assembler.toState(match);
    }

    @PostMapping({"/internal/logic/games/{id}/abandon", "/internal/logic/games/{id}/abandon/"})
    ResponseEntity<GameState> abandonMatch(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match match = findMatch(id);

        if(requestBody == null || !isColor(requestBody.side())){
            throw RequestNotValidException.notValid("side debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
        }

        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }

        match.finishAndUpdateVersion(Color.WHITE.toString().equals(requestBody.side()) ? Color.BLACK.toString() : Color.WHITE.toString(), EndReason.ABANDONMENT.toString());

        repository.save(match);

        publisher.publishFinished(match);

        return ResponseEntity.ok(assembler.toState(match));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/offer", "/internal/logic/games/{id}/draw/offer/"})
    ResponseEntity<GameState> offerDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match match = findMatch(id);

        if(requestBody == null || !isColor(requestBody.side())){
            throw RequestNotValidException.notValid("side debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
        }

        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }

        if(match.getDrawOffer() != null){
            throw CannotOfferDrawException.alreadyOffered();
        }

        // drawOffer es el color de quien ofrece (contrato): accept/decline/cancel lo comprueban así.
        match.setDrawOffer(requestBody.side());

        match.updateVersion();

        return ResponseEntity.ok(assembler.toState(repository.save(match)));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/accept", "/internal/logic/games/{id}/draw/accept/"})
    ResponseEntity<GameState> acceptDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match match = findMatch(id);

        if(requestBody == null || !isColor(requestBody.side())){
            throw RequestNotValidException.notValid("side debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
        }

        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }

        if(match.getDrawOffer() == null){
            throw CannotReplyToDrawException.notOffered(true);
        }

        if(match.getDrawOffer().equals(requestBody.side())){
            throw CannotReplyToDrawException.notAllowed();
        }

        match.finishAndUpdateVersion(Result.DRAW.toString(), EndReason.DRAW.toString());

        repository.save(match);

        publisher.publishFinished(match);

        return ResponseEntity.ok(assembler.toState(match));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/decline", "/internal/logic/games/{id}/draw/decline/"})
    ResponseEntity<GameState> declineDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match match = findMatch(id);

        if(requestBody == null || !isColor(requestBody.side())){
            throw RequestNotValidException.notValid("side debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
        }

        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }

        if(match.getDrawOffer() == null){
            throw CannotReplyToDrawException.notOffered(false);
        }

        if(match.getDrawOffer().equals(requestBody.side())){
            throw CannotReplyToDrawException.notAllowed();
        }

        match.setDrawOffer(null);

        match.updateVersion();

        return ResponseEntity.ok(assembler.toState(repository.save(match)));
    }

    @PostMapping({"/internal/logic/games/{id}/draw/cancel", "/internal/logic/games/{id}/draw/cancel/"})
    ResponseEntity<GameState> cancelDraw(@PathVariable("id") String id, @RequestBody MatchResultRequest requestBody){
        Match match = findMatch(id);

        if(requestBody == null || !isColor(requestBody.side())){
            throw RequestNotValidException.notValid("side debe ser \"" + Color.WHITE.toString() + "\" o \"" + Color.BLACK.toString() + "\"");
        }

        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }

        if(match.getDrawOffer() == null){
            throw CannotReplyToDrawException.notOffered(false);
        }

        if(!match.getDrawOffer().equals(requestBody.side())){
            throw CannotReplyToDrawException.notAllowed();
        }

        match.setDrawOffer(null);

        match.updateVersion();

        return ResponseEntity.ok(assembler.toState(repository.save(match)));
    }

    @PostMapping({"/internal/logic/games/{id}/timeout", "/internal/logic/games/{id}/timeout/"})
    ResponseEntity<TimeoutResponse> timeoutMatch(@PathVariable("id") String id, @RequestBody ExpectedVersionRequestBody requestBody){
        Match match = findMatch(id);

        if(requestBody == null || requestBody.expectedVersion() == null){
            throw RequestNotValidException.notValid("Falta el campo expectedVersion");
        }
        if(!match.canBeOperatedOn()){
            throw MatchNotInProgressException.matchNotInProgress();
        }
        if(match.getVersion() != requestBody.expectedVersion()){
            throw VersionConflictException.versionConflict();
        }
        if(!match.isTimedOut()){
            throw ClockException.notTimedOut();
        }

        match.finishAndUpdateVersion(match.getTurn().equals(Color.WHITE.toString()) ? Color.BLACK.toString() : Color.WHITE.toString(), EndReason.TIMEOUT.toString());

        repository.save(match);

        publisher.publishFinished(match);

        return ResponseEntity.ok(new TimeoutResponse(id, match.getStatus(), match.getResult(), match.getEndReason(), match.getFinishedAt().toString()));
    }

    @PostMapping({"/internal/logic/games/{id}/expire", "/internal/logic/games/{id}/expire/"})
    ResponseEntity<GameState> expireWaitingMatch(@PathVariable("id") String id, @RequestBody ExpectedVersionRequestBody requestBody){
        Match match = findMatch(id);

        if(requestBody == null || requestBody.expectedVersion() == null){
            throw RequestNotValidException.notValid("Falta el campo expectedVersion");
        }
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

        repository.save(match);

        publisher.publishFinished(match);

        return ResponseEntity.ok(assembler.toState(match));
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
            result.add(new ExpiredQueryResponse(expiredMatch.getGameId(), expiredMatch.getVersion(), expiredMatch.isExpiredFromWaiting() ? EndReason.EXPIRED.toString() : EndReason.TIMEOUT.toString()));
        }

        return ResponseEntity.ok(result);
    }

    @GetMapping({"/internal/logic/games/{id}/analysis-input", "/internal/logic/games/{id}/analysis-input/"})
    ResponseEntity<MatchAnalysis> obtainAnalysisInput(@PathVariable("id") String id){
        Match match = findMatch(id);

        if(!match.isFinished()){
            throw MatchNotFinishedException.notFinished();
        }

        return ResponseEntity.ok(new MatchAnalysis(id, match.getInitialFen(), match.getStatus(), match.getStatus(), match.getMovements()));
    }
    
    @PatchMapping({"/internal/logic/games/{id}/visibility", "/internal/logic/games/{id}/visibility/"})
    ResponseEntity<GameState> updateVisibility(@PathVariable("id") String id, @RequestBody UpdateVisibilityRequest requestBody){
        Match foundMatch = findMatch(id);

        if(foundMatch.getVersion() != requestBody.expectedVersion()){
            throw VersionConflictException.versionConflict();
        }

        foundMatch.setVisibility(requestBody.visibility());

        foundMatch.updateVersion();

        repository.save(foundMatch);

        return ResponseEntity.ok(assembler.toState(foundMatch));
    }

    @DeleteMapping({"/internal/logic/users/{userId}", "/internal/logic/users/{userId}/"})
    ResponseEntity<Void> anonymizeUser(@PathVariable("userId") String userId){
        List<Match> userMatches = repository.findByParticipantsUserId(userId);

        for(Match match : userMatches){
            List<Participant> participants = match.getParticipants();
            for(Participant participant : participants){
                if(participant.userId().equals(userId)){
                    if(match.getStatus().equals(Status.IN_PROGRESS.toString()) && match.getMode().equals(Mode.MULTIPLAYER.toString())){
                        match.finishAndUpdateVersion(Color.WHITE.toString().equals(participant.color()) ? Color.BLACK.toString() : Color.WHITE.toString(), EndReason.ABANDONMENT.toString());

                        match.anonymize(userId);

                        repository.save(match);
                        
                        publisher.publishFinished(match);
                    }else{
                        if(match.getStatus().equals(Status.WAITING.toString()) || match.getMode().equals(Mode.LOCAL.toString()) || match.getMode().equals(Mode.VS_BOT.toString())){
                            match.finish(null, EndReason.ACCOUNT_DELETED.toString());
                        }
                        
                        match.anonymize(userId);

                        match.updateVersion();

                        repository.save(match);

                        publisher.publishFinished(match);
                    }
                }
            }
        }

        return ResponseEntity.noContent().build();
    }

    @GetMapping({"/health", "/health/"})
    Map<String, String> health(){
        return Map.of("status", "ok");
    }

    private Match findMatch(String gameId){
        return repository.findByGameId(gameId).orElseThrow(() -> MatchNotFoundException.notFound(gameId));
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
