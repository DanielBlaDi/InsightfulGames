-- Ventana compartida, incluso al reemplazar un gateway o durante un rollout de Auth.
CREATE TABLE IF NOT EXISTS auth_request_quota (
    user_id         VARCHAR(36) NOT NULL,
    operation       VARCHAR(24) NOT NULL,
    request_times   VARCHAR(100) NOT NULL DEFAULT '',
    expires_at_ms   BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, operation),
    INDEX idx_quota_expiration (expires_at_ms)
);
