package com.prototipo.auth.controller;

import java.util.Map;
import java.util.Set;
import java.util.UUID;

import com.prototipo.auth.exception.ApiException;
import com.prototipo.auth.security.JwtService;
import com.prototipo.auth.service.RequestQuota;
import io.jsonwebtoken.Claims;
import io.jsonwebtoken.JwtException;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class QuotaController {
    private static final Set<String> OPERATIONS = Set.of("create-game", "create-analysis", "import-pgn");
    private final JwtService jwt;
    private final RequestQuota quotas;

    public QuotaController(JwtService jwt, RequestQuota quotas) {
        this.jwt = jwt;
        this.quotas = quotas;
    }

    @PostMapping("/internal/auth/quota/{operation}")
    public ResponseEntity<?> consume(@PathVariable String operation,
            @RequestHeader(value = HttpHeaders.AUTHORIZATION, required = false) String authorization) {
        String userId = authenticatedUser(authorization);
        if (!OPERATIONS.contains(operation)) {
            throw ApiException.validation("Operación sin cuota");
        }
        long retry = quotas.consume(userId, operation);
        if (retry == 0) {
            return ResponseEntity.noContent().build();
        }
        return ResponseEntity.status(HttpStatus.TOO_MANY_REQUESTS)
            .header(HttpHeaders.RETRY_AFTER, Long.toString(retry))
            .body(Map.of("error", Map.of("code", "RATE_LIMIT_EXCEEDED", "message", "Se agotó la cuota de esta operación")));
    }

    private String authenticatedUser(String authorization) {
        if (authorization != null && authorization.regionMatches(true, 0, "Bearer ", 0, 7)) {
            try {
                Claims claims = jwt.validarToken(authorization.substring(7).strip());
                String subject = claims.getSubject();
                if (subject != null && claims.getExpiration() != null) {
                    String userId = UUID.fromString(subject).toString();
                    if (userId.equalsIgnoreCase(subject)) {
                        return userId;
                    }
                }
            } catch (JwtException | IllegalArgumentException ignored) {
                // El cuerpo y los logs no incluyen el token.
            }
        }
        throw new ApiException(HttpStatus.UNAUTHORIZED, "UNAUTHORIZED", "Sesión ausente, inválida o vencida");
    }
}
