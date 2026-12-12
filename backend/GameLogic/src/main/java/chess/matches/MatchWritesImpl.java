package chess.matches;

import java.time.Instant;
import java.util.Optional;

import org.springframework.data.domain.Sort;
import org.springframework.data.mongodb.core.FindAndModifyOptions;
import org.springframework.data.mongodb.core.MongoTemplate;
import org.springframework.data.mongodb.core.query.Criteria;
import org.springframework.data.mongodb.core.query.Query;
import org.springframework.data.mongodb.core.query.Update;

/** Spring Data la une a MatchRepository por el nombre (interfaz + "Impl"). */
public class MatchWritesImpl implements MatchWrites{
    private final MongoTemplate mongoTemplate;

    public MatchWritesImpl(MongoTemplate mongoTemplate){
        this.mongoTemplate = mongoTemplate;
    }

    @Override
    public boolean replaceIfUnchanged(Match match, Match.Revision loaded){
        // Los campos del outbox cambian sin subir version (los escribe el publicador): se comparan también para
        // que reemplazar el documento completo no deshaga una confirmación o una reserva.
        Query unchanged = Query.query(Criteria.where("_id").is(match.getGameId())
            .and("version").is(loaded.version())
            .and("finishedEventPublished").is(loaded.finishedEventPublished())
            .and("finishedEventClaimedUntil").is(loaded.finishedEventClaimedUntil()));

        return mongoTemplate.replace(unchanged, match).getMatchedCount() == 1;
    }

    @Override
    public Optional<Match> claimPendingFinishedEvent(Instant finishedBefore, Instant now, Instant claimUntil){
        Query pending = Query.query(Criteria.where("finishedEventPublished").is(false)
            .and("finishedAt").lt(finishedBefore)
            .orOperator(
                Criteria.where("finishedEventClaimedUntil").is(null),
                Criteria.where("finishedEventClaimedUntil").lte(now)
            )).with(Sort.by("finishedAt"));

        return Optional.ofNullable(mongoTemplate.findAndModify(
            pending,
            Update.update("finishedEventClaimedUntil", claimUntil),
            FindAndModifyOptions.options().returnNew(true),
            Match.class
        ));
    }
}
