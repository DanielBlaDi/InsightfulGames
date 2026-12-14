package com.chess.gameservice.config;

import com.chess.gameservice.websocket.GameWebSocketHandler;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Configuration;
import org.springframework.web.socket.config.annotation.EnableWebSocket;
import org.springframework.web.socket.config.annotation.WebSocketConfigurer;
import org.springframework.web.socket.config.annotation.WebSocketHandlerRegistry;

@Configuration
@EnableWebSocket
public class WebSocketConfig implements WebSocketConfigurer {

    /** Ruta interna del contrato (12.4.1). La pública, /ws/games/{id}, la atiende el gateway web. */
    public static final String GAME_SOCKET_PATH = "/internal/single-player/ws/games/*";

    private final GameWebSocketHandler handler;
    private final String[] allowedOrigins;

    public WebSocketConfig(GameWebSocketHandler handler, @Value("${websocket.allowed-origins}") String[] allowedOrigins) {
        this.handler = handler;
        this.allowedOrigins = allowedOrigins;
    }

    @Override
    public void registerWebSocketHandlers(WebSocketHandlerRegistry registry) {
        // El gateway ya valida Origin y sesión (contrato, 12.7) y se conecta sin Origin, que siempre se acepta. Esto
        // rechaza a un navegador que llegara aquí sin pasar por él. Sin orígenes configurados, solo el propio.
        registry.addHandler(handler, GAME_SOCKET_PATH).setAllowedOrigins(allowedOrigins);
    }
}
