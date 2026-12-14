package gamelogic

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"insightfulgames/multiplayer-component/internal/domain"
)

type Client struct {
	baseURL string
	http    *http.Client
}

type Response struct {
	State      domain.GameState
	StatusCode int
}

type APIError struct {
	StatusCode int
	Code       string
	Message    string
}

func (e *APIError) Error() string {
	return fmt.Sprintf("Game Logic returned %d %s: %s", e.StatusCode, e.Code, e.Message)
}

func NewClient(baseURL string, timeout time.Duration) *Client {
	return &Client{
		baseURL: strings.TrimRight(baseURL, "/"),
		http:    &http.Client{Timeout: timeout},
	}
}

func (c *Client) Get(ctx context.Context, gameID string) (Response, error) {
	return c.request(ctx, http.MethodGet, gamePath(gameID, ""), nil)
}

func (c *Client) GetByMatch(ctx context.Context, matchID string) (Response, error) {
	return c.request(ctx, http.MethodGet, "/internal/logic/games/by-match/"+url.PathEscape(matchID), nil)
}

// Abandon cierra la partida solo si sigue en expectedVersion, la versión con la que se decidió el abandono.
func (c *Client) Abandon(ctx context.Context, gameID, side string, expectedVersion int64) (Response, error) {
	return c.request(ctx, http.MethodPost, gamePath(gameID, "/abandon"), map[string]any{"side": side, "expectedVersion": expectedVersion})
}

// ActiveMultiplayer devuelve las partidas multijugador en curso.
func (c *Client) ActiveMultiplayer(ctx context.Context) ([]domain.GameState, error) {
	raw, _, err := c.send(ctx, http.MethodGet, "/internal/logic/games/active-multiplayer", nil, 64<<20)
	if err != nil {
		return nil, err
	}
	var items []json.RawMessage
	if err := json.Unmarshal(raw, &items); err != nil {
		return nil, fmt.Errorf("decode Game Logic response: %w", err)
	}
	states := make([]domain.GameState, 0, len(items))
	for _, item := range items {
		state, err := domain.DecodeGameState(item)
		if err != nil {
			return nil, fmt.Errorf("decode Game Logic response: %w", err)
		}
		states = append(states, state)
	}
	return states, nil
}

func gamePath(gameID, suffix string) string {
	return "/internal/logic/games/" + url.PathEscape(gameID) + suffix
}

func (c *Client) request(ctx context.Context, method, path string, body any) (Response, error) {
	raw, status, err := c.send(ctx, method, path, body, 2<<20)
	if err != nil {
		return Response{}, err
	}
	state, err := domain.DecodeGameState(raw)
	if err != nil {
		return Response{}, fmt.Errorf("decode Game Logic response: %w", err)
	}
	return Response{State: state, StatusCode: status}, nil
}

func (c *Client) send(ctx context.Context, method, path string, body any, limit int64) ([]byte, int, error) {
	var requestBody io.Reader
	if body != nil {
		encoded, err := json.Marshal(body)
		if err != nil {
			return nil, 0, fmt.Errorf("encode Game Logic request: %w", err)
		}
		requestBody = bytes.NewReader(encoded)
	}

	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, requestBody)
	if err != nil {
		return nil, 0, fmt.Errorf("create Game Logic request: %w", err)
	}
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}

	response, err := c.http.Do(req)
	if err != nil {
		return nil, 0, fmt.Errorf("call Game Logic: %w", err)
	}
	defer response.Body.Close()

	raw, err := io.ReadAll(io.LimitReader(response.Body, limit))
	if err != nil {
		return nil, 0, fmt.Errorf("read Game Logic response: %w", err)
	}
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		var envelope domain.ErrorEnvelope
		if err := json.Unmarshal(raw, &envelope); err != nil {
			return nil, 0, &APIError{StatusCode: response.StatusCode, Code: "UPSTREAM_ERROR", Message: "Game Logic returned an invalid error response"}
		}
		return nil, 0, &APIError{
			StatusCode: response.StatusCode,
			Code:       envelope.Error.Code,
			Message:    envelope.Error.Message,
		}
	}

	return raw, response.StatusCode, nil
}
