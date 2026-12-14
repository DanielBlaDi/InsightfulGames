package service

import (
	"context"
	"testing"
	"time"

	"insightfulgames/multiplayer-component/internal/domain"
	"insightfulgames/multiplayer-component/internal/realtime"
)

// restarted es un proceso nuevo del hub sobre el mismo Game Logic: no conserva nada en memoria.
func restarted(logic *fakeLogic) (*Service, *realtime.Hub) {
	app, hub := newTestServiceWithHub(logic)
	app.reconnectWindow = 60 * time.Millisecond
	app.retryDelay = 10 * time.Millisecond
	return app, hub
}

func (f *fakeLogic) current(gameID string) domain.GameState {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.statesByGameID[gameID]
}

func waitFinished(t *testing.T, logic *fakeLogic, gameID string) domain.GameState {
	t.Helper()
	for deadline := time.Now().Add(2 * time.Second); time.Now().Before(deadline); time.Sleep(5 * time.Millisecond) {
		if state := logic.current(gameID); state.IsFinished() {
			return state
		}
	}
	t.Fatal("the abandoned match was never closed")
	return domain.GameState{}
}

func TestRestartKeepsAPendingAbandonment(t *testing.T) {
	logic := newFakeLogic()
	before, _ := newTestServiceWithHub(logic)
	joined := joinMatch(t, logic, createMatch(t, logic))
	publish(t, before, joined, nil)
	before.Disconnected(joined.MatchID, creatorID)
	session := before.getSession(joined.MatchID)
	session.mu.Lock()
	before.cancelTimers(session) // el proceso muere: su temporizador no llega a dispararse
	session.mu.Unlock()

	after, _ := restarted(logic)
	logic.unavailable = 2 // y Game Logic tarda en estar disponible
	after.RecoverDeadlines(context.Background())

	if state := waitFinished(t, logic, joined.GameID); *state.EndReason != "abandonment" {
		t.Fatalf("endReason = %s", *state.EndReason)
	}
}

func TestRestartDoesNotAbandonAPlayerWhoCameBack(t *testing.T) {
	logic := newFakeLogic()
	joined := joinMatch(t, logic, createMatch(t, logic))

	connected, hub := restarted(logic)
	hub.Add(joined.MatchID, realtime.NewClient(creatorID, nil)) // volvió antes de la recuperación
	connected.RecoverDeadlines(context.Background())

	later, _ := restarted(logic)
	later.RecoverDeadlines(context.Background())
	later.Connected(joined.MatchID, creatorID) // volvió dentro del plazo

	time.Sleep(200 * time.Millisecond)
	if logic.current(joined.GameID).IsFinished() {
		t.Fatal("a connected player lost by abandonment")
	}
}

func TestRecoveryIgnoresWaitingMatches(t *testing.T) {
	logic := newFakeLogic()
	created := createMatch(t, logic)
	app, _ := restarted(logic)
	app.RecoverDeadlines(context.Background())
	time.Sleep(150 * time.Millisecond)
	if logic.current(created.GameID).IsFinished() {
		t.Fatal("a waiting invitation was abandoned")
	}
}

func TestAbandonmentIsRetriedWhileGameLogicIsDown(t *testing.T) {
	logic := newFakeLogic()
	app, _ := restarted(logic)
	joined := joinMatch(t, logic, createMatch(t, logic))
	publish(t, app, joined, nil)
	logic.mu.Lock()
	logic.unavailable = 3
	logic.mu.Unlock()

	app.Disconnected(joined.MatchID, creatorID)

	waitFinished(t, logic, joined.GameID)
}

func TestAMoveMadeBeforeTheDeadlineIsNotAnAbandonment(t *testing.T) {
	logic := newFakeLogic()
	app, _ := restarted(logic)
	joined := joinMatch(t, logic, createMatch(t, logic))
	publish(t, app, joined, nil)
	app.Disconnected(joined.MatchID, creatorID)
	// El jugador movió y el aviso del gateway al hub se perdió: la sesión sigue en la versión anterior.
	if _, err := logic.Move(context.Background(), joined.GameID, "e2e4", joined.Version); err != nil {
		t.Fatal(err)
	}

	time.Sleep(250 * time.Millisecond)

	if logic.current(joined.GameID).IsFinished() {
		t.Fatal("the match was abandoned with a stale version")
	}
}

// Al menos una vez: tras un reinicio, el mismo game.finished puede llegar de nuevo a un proceso que no lo recuerda.
func TestRepeatedGameFinishedIsHarmless(t *testing.T) {
	const eventID = "99999999-9999-4999-8999-999999999999"
	logic := newFakeLogic()
	app, hub := newTestServiceWithHub(logic)
	joined := joinMatch(t, logic, createMatch(t, logic))
	publish(t, app, joined, nil)
	client := realtime.NewClient(rivalID, nil)
	hub.Add(joined.MatchID, client)
	logic.markFinished(joined.MatchID)

	for range 3 {
		if err := app.HandleGameFinished(context.Background(), eventID, joined.MatchID); err != nil {
			t.Fatal(err)
		}
	}
	readMessageTypes(t, client, 2) // state y game_over, una sola vez
	assertNoMessage(t, client)

	after, _ := newTestServiceWithHub(logic)
	if err := after.HandleGameFinished(context.Background(), eventID, joined.MatchID); err != nil {
		t.Fatal(err)
	}
}
