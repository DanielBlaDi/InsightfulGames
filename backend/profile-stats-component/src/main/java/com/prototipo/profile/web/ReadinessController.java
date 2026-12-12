package com.prototipo.profile.web;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

import javax.sql.DataSource;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.Map;

/**
 * GET /ready: ¿puede atender peticiones? Depende solo de su base de datos; sin RabbitMQ sigue atendiendo.
 * GET /health solo dice que el proceso responde: reiniciarlo no arregla la base.
 */
@RestController
public class ReadinessController {

    private static final Logger log = LoggerFactory.getLogger(ReadinessController.class);
    private static final int TIMEOUT_SECONDS = 2;

    private final DataSource dataSource;

    public ReadinessController(DataSource dataSource) {
        this.dataSource = dataSource;
    }

    @GetMapping("/ready")
    public ResponseEntity<Map<String, String>> ready() {
        try (Connection connection = dataSource.getConnection()) {
            if (connection.isValid(TIMEOUT_SECONDS)) {
                return ResponseEntity.ok(Map.of("status", "ok"));
            }
        } catch (SQLException e) {
            log.warn("La base de datos no responde: {}", e.getClass().getSimpleName());
        }
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
                .body(Map.of("status", "unavailable", "dependency", "postgresql"));
    }
}
