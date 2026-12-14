package chess;

import java.util.Map;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.data.mongodb.core.MongoTemplate;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * GET /ready: ¿puede atender peticiones? Depende de MongoDB. RabbitMQ no cuenta: sin él las partidas siguen y los
 * eventos esperan en el outbox. GET /health solo dice que el proceso responde: reiniciarlo no arregla la base.
 */
@RestController
public class ReadinessController{
    private static final Logger log = LoggerFactory.getLogger(ReadinessController.class);

    private final MongoTemplate mongoTemplate;

    public ReadinessController(MongoTemplate mongoTemplate){
        this.mongoTemplate = mongoTemplate;
    }

    @GetMapping("/ready")
    ResponseEntity<Map<String, String>> ready(){
        try{
            mongoTemplate.executeCommand("{ ping: 1 }");
            return ResponseEntity.ok(Map.of("status", "ok"));
        }catch(RuntimeException e){
            log.warn("MongoDB no responde: {}", e.getClass().getSimpleName());
            return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).body(Map.of("status", "unavailable", "dependency", "mongodb"));
        }
    }
}
