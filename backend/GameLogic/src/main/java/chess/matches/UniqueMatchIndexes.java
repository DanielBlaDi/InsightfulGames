package chess.matches;

import java.util.List;

import org.bson.Document;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.InitializingBean;
import org.springframework.boot.autoconfigure.condition.ConditionalOnBooleanProperty;
import org.springframework.data.mongodb.core.MongoTemplate;
import org.springframework.stereotype.Component;

import com.mongodb.client.MongoCollection;
import com.mongodb.client.model.IndexOptions;
import com.mongodb.client.model.Indexes;

/**
 * Índices únicos de matchId y creationKey: son la garantía de que una creación repetida o simultánea no deja dos
 * partidas. No se declaran con @Indexed porque las bases existentes ya tienen índices NO únicos sobre los mismos
 * campos y MongoDB rechaza crear el único mientras existan: aquí se sustituyen al arrancar, antes de atender
 * peticiones. Es repetible y admite varias instancias arrancando a la vez.
 *
 * Si ya hay duplicados no se borra nada: el servicio no arranca e indica cuáles son, porque decidir qué partida
 * conservar no es tarea del arranque.
 */
@Component
@ConditionalOnBooleanProperty("spring.data.mongodb.auto-index-creation")
public class UniqueMatchIndexes implements InitializingBean{
    private static final Logger log = LoggerFactory.getLogger(UniqueMatchIndexes.class);
    private static final int INDEX_NOT_FOUND = 27;
    private static final int NAMESPACE_NOT_FOUND = 26;

    private final MongoTemplate mongoTemplate;

    public UniqueMatchIndexes(MongoTemplate mongoTemplate){
        this.mongoTemplate = mongoTemplate;
    }

    @Override
    public void afterPropertiesSet(){
        MongoCollection<Document> games = mongoTemplate.getCollection("games");
        ensureUnique(games, "matchId");
        ensureUnique(games, "creationKey");
    }

    private void ensureUnique(MongoCollection<Document> games, String field){
        String uniqueName = "uq_" + field;
        for(Document index : games.listIndexes()){
            if(uniqueName.equals(index.getString("name")) && Boolean.TRUE.equals(index.getBoolean("unique"))){
                return;
            }
        }

        // Solo los textos: las partidas sin el campo (local, vs_bot, anonimizadas) no compiten entre sí.
        Document onlyStrings = new Document(field, new Document("$type", "string"));
        List<Document> duplicated = games.aggregate(List.of(
            new Document("$match", onlyStrings),
            new Document("$group", new Document("_id", "$" + field)
                .append("count", new Document("$sum", 1))
                .append("games", new Document("$push", "$_id"))),
            new Document("$match", new Document("count", new Document("$gt", 1))),
            new Document("$limit", 20)
        )).allowDiskUse(true).into(new java.util.ArrayList<>());

        if(!duplicated.isEmpty()){
            throw new IllegalStateException("No se puede crear el índice único de " + field
                + ": hay partidas duplicadas que deben resolverse a mano (gameId, hasta 20 grupos): "
                + duplicated.stream().map(group -> group.get("games").toString()).toList());
        }

        dropIfPresent(games, field); // nombre que Spring Data le daba al índice no único
        games.createIndex(Indexes.ascending(field), new IndexOptions().name(uniqueName).unique(true).partialFilterExpression(onlyStrings));
        log.info("Índice único {} listo", uniqueName);
    }

    private static void dropIfPresent(MongoCollection<Document> games, String name){
        try{
            games.dropIndex(name);
        }catch(com.mongodb.MongoCommandException e){
            if(e.getErrorCode() != INDEX_NOT_FOUND && e.getErrorCode() != NAMESPACE_NOT_FOUND){
                throw e;
            }
        }
    }
}
