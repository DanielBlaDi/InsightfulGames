import { useCallback, useEffect, useRef, useState } from 'react';
import type { Color } from '../game/types';
import { fetchAnalysisResult, fetchAnalysisStatus, fetchGameData, requestAnalysis } from './api';
import type { GameMoveData } from './api';
import AnalysisBoard from './AnalysisBoard';
import AnalysisNavigation from './AnalysisNavigation';
import EvalBar from './EvalBar';
import MoveList from './MoveList';
import type { AnalysisMoveItem, AnalysisResultData, AnalysisStatus } from './types';

interface AnalysisModalProps {
  gameId: string;
  onClose: () => void;
}

type ModalState =
  | { kind: 'requesting' }
  | { kind: 'polling'; status: AnalysisStatus; elapsedSeconds: number }
  | {
      kind: 'completed';
      status: AnalysisStatus;
      result: AnalysisResultData;
      gameMoves: GameMoveData[];
      initialFen: string;
      playerColor: Color | null;
    }
  | { kind: 'failed'; message: string; retryable: boolean; status?: AnalysisStatus };

const CLASSIFICATION_LABEL: Record<string, { label: string; badge: string }> = {
  best: { label: '¡Mejor jugada!', badge: 'bg-emerald-500/10 text-emerald-600 border-emerald-500/30' },
  good: { label: 'Buena', badge: 'bg-blue-500/10 text-blue-600 border-blue-500/30' },
  inaccuracy: { label: 'Imprecisión', badge: 'bg-amber-500/10 text-amber-700 border-amber-500/30' },
  mistake: { label: 'Error', badge: 'bg-orange-500/10 text-orange-700 border-orange-500/30' },
  blunder: { label: 'Grave error', badge: 'bg-red-500/10 text-red-600 border-red-500/30' },
  book: { label: 'Teoría', badge: 'bg-purple-500/10 text-purple-600 border-purple-500/30' },
};

const DEFAULT_FEN = 'rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1';

export default function AnalysisModal({ gameId, onClose }: AnalysisModalProps) {
  const [state, setState] = useState<ModalState>({ kind: 'requesting' });
  const [attempt, setAttempt] = useState(0);
  const [currentPly, setCurrentPly] = useState(0);
  const [flipped, setFlipped] = useState(false);
  const [autoPlaying, setAutoPlaying] = useState(false);
  const activeStatusRef = useRef<AnalysisStatus | null>(null);

  // Cierra con Escape
  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [onClose]);

  // Navegación con flechas del teclado
  useEffect(() => {
    if (state.kind !== 'completed') return;
    const maxPly = state.result.moves?.length ?? 0;

    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'ArrowLeft') {
        e.preventDefault();
        setCurrentPly((p) => Math.max(0, p - 1));
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        setCurrentPly((p) => Math.min(maxPly, p + 1));
      } else if (e.key === 'Home') {
        e.preventDefault();
        setCurrentPly(0);
      } else if (e.key === 'End') {
        e.preventDefault();
        setCurrentPly(maxPly);
      }
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [state.kind, state.kind === 'completed' ? state.result.moves?.length : 0]);

  // Auto-play: avanza una jugada cada 1 segundo
  useEffect(() => {
    if (!autoPlaying || state.kind !== 'completed') return;
    const maxPly = state.result.moves?.length ?? 0;
    const interval = setInterval(() => {
      setCurrentPly((p) => {
        if (p >= maxPly) {
          setAutoPlaying(false);
          return p;
        }
        return p + 1;
      });
    }, 1000);
    return () => clearInterval(interval);
  }, [autoPlaying, state.kind, state.kind === 'completed' ? state.result.moves?.length : 0]);

  // Solicitud inicial o reintento
  useEffect(() => {
    let cancelled = false;

    void requestAnalysis(gameId).then((res) => {
      if (cancelled) return;
      if (res.kind === 'unauthenticated') {
        setState({
          kind: 'failed',
          message: 'Tu sesión ha expirado. Por favor, vuelve a iniciar sesión.',
          retryable: false,
        });
        return;
      }
      if (res.kind !== 'ok') {
        setState({
          kind: 'failed',
          message: res.message,
          retryable: false,
        });
        return;
      }

      activeStatusRef.current = res.status;

      if (res.status.status === 'completed') {
        void loadCompletedAnalysis(res.status, cancelled);
      } else if (res.status.status === 'failed') {
        setState({
          kind: 'failed',
          message: res.status.error || 'El análisis falló en el motor de evaluación.',
          retryable: res.status.retryable,
          status: res.status,
        });
      } else {
        setState({ kind: 'polling', status: res.status, elapsedSeconds: 0 });
      }
    });

    async function loadCompletedAnalysis(status: AnalysisStatus, wasCancelled: boolean) {
      const resResult = await fetchAnalysisResult(status.analysisId);
      if (wasCancelled) return;
      if (resResult.kind !== 'ok') {
        setState({
          kind: 'failed',
          message: 'El análisis figura como terminado pero no se pudo descargar el informe.',
          retryable: true,
          status,
        });
        return;
      }

      // Obtener los datos de la partida (FEN por jugada)
      const gameRes = await fetchGameData(gameId);
      const gameMoves = gameRes.kind === 'ok' ? gameRes.game.moves : [];
      const initialFen = gameRes.kind === 'ok' ? (gameRes.game.initialFen ?? DEFAULT_FEN) : DEFAULT_FEN;
      const playerColor: Color | null =
        gameRes.kind === 'ok' && gameRes.game.participants?.length === 1
          ? gameRes.game.participants[0].color
          : null;

      if (!wasCancelled) {
        setState({
          kind: 'completed',
          status,
          result: resResult.result,
          gameMoves,
          initialFen,
          playerColor,
        });
      }
    }

    return () => {
      cancelled = true;
    };
  }, [gameId, attempt]);

  const pollingAnalysisId = state.kind === 'polling' ? state.status.analysisId : null;

  // Polling cada 3 segundos si está en pending o processing
  useEffect(() => {
    if (!pollingAnalysisId) return;

    let cancelled = false;

    const interval = setInterval(() => {
      setState((prev) => (prev.kind === 'polling' ? { ...prev, elapsedSeconds: prev.elapsedSeconds + 3 } : prev));

      void fetchAnalysisStatus(pollingAnalysisId).then((res) => {
        if (cancelled) return;
        if (res.kind === 'ok') {
          activeStatusRef.current = res.status;

          if (res.status.status === 'completed') {
            void (async () => {
              const resResult = await fetchAnalysisResult(pollingAnalysisId);
              if (cancelled) return;
              if (resResult.kind === 'ok') {
                const gameRes = await fetchGameData(gameId);
                const gameMoves = gameRes.kind === 'ok' ? gameRes.game.moves : [];
                const initialFen = gameRes.kind === 'ok' ? (gameRes.game.initialFen ?? DEFAULT_FEN) : DEFAULT_FEN;
                const playerColor: Color | null =
                  gameRes.kind === 'ok' && gameRes.game.participants?.length === 1
                    ? gameRes.game.participants[0].color
                    : null;
                if (!cancelled) {
                  setState({
                    kind: 'completed',
                    status: res.status,
                    result: resResult.result,
                    gameMoves,
                    initialFen,
                    playerColor,
                  });
                }
              } else {
                setState({
                  kind: 'failed',
                  message: 'No se pudo obtener el resultado del análisis terminado.',
                  retryable: true,
                  status: res.status,
                });
              }
            })();
          } else if (res.status.status === 'failed') {
            setState({
              kind: 'failed',
              message: res.status.error || 'El análisis falló en el procesamiento.',
              retryable: res.status.retryable,
              status: res.status,
            });
          }
        }
      });
    }, 3000);

    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [pollingAnalysisId, gameId]);

  const handleRetry = () => {
    setState({ kind: 'requesting' });
    setAttempt((n) => n + 1);
  };

  // --- Helpers de navegación para el estado completed ---

  const getFenAtPly = useCallback(
    (ply: number): string => {
      if (state.kind !== 'completed') return DEFAULT_FEN;
      if (ply === 0) return state.initialFen;
      const gm = state.gameMoves.find((m) => m.ply === ply);
      return gm?.fenAfter ?? state.initialFen;
    },
    [state],
  );

  const getUciAtPly = useCallback(
    (ply: number): string | null => {
      if (state.kind !== 'completed' || ply === 0) return null;
      const gm = state.gameMoves.find((m) => m.ply === ply);
      return gm?.uci ?? null;
    },
    [state],
  );

  const getEvalAtPly = useCallback(
    (ply: number): number | null => {
      if (state.kind !== 'completed' || !state.result.moves) return null;
      if (ply === 0) {
        // Usar evalBefore de la primera jugada
        const first = state.result.moves[0];
        return first?.evalBefore ?? null;
      }
      const am = state.result.moves.find((m) => m.ply === ply);
      return am?.evalAfter ?? null;
    },
    [state],
  );

  const getClassificationAtPly = useCallback(
    (ply: number): AnalysisMoveItem | null => {
      if (state.kind !== 'completed' || !state.result.moves) return null;
      return state.result.moves.find((m) => m.ply === ply) ?? null;
    },
    [state],
  );

  // Orientación del tablero: color del jugador si se conoce, si no blancas
  const baseOrientation: Color =
    state.kind === 'completed' && state.playerColor ? state.playerColor : 'white';
  const orientation: Color = flipped
    ? (baseOrientation === 'white' ? 'black' : 'white')
    : baseOrientation;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="analysis-dialog-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-2 sm:p-4 bg-black/60 backdrop-blur-sm overflow-y-auto"
    >
      <div className="relative w-full max-w-7xl bg-surface rounded-2xl shadow-2xl border border-outline-variant/40 overflow-hidden flex flex-col max-h-[96vh] my-auto">
        {/* Cabecera */}
        <header className="px-4 py-3 border-b border-outline-variant/30 bg-surface-container-low flex items-center justify-between gap-3 shrink-0">
          <div className="flex items-center gap-3">
            <div className="w-9 h-9 rounded-xl bg-primary/10 text-primary flex items-center justify-center">
              <span className="material-symbols-outlined text-[22px]">psychology</span>
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h2 id="analysis-dialog-title" className="font-headline-sm text-headline-sm text-on-surface">
                  Análisis con Tutor IA
                </h2>
                <span className="px-2 py-0.5 rounded-full bg-primary/10 text-primary font-label-sm text-label-sm uppercase tracking-wider">
                  Stockfish
                </span>
              </div>
              <p className="font-body-sm text-body-sm text-on-surface-variant font-mono">
                Partida {gameId.slice(0, 8)}…
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Cerrar modal de análisis"
            className="w-9 h-9 rounded-full bg-surface-container-high hover:bg-surface-container-highest text-on-surface flex items-center justify-center transition-colors cursor-pointer"
          >
            <span className="material-symbols-outlined text-[20px]">close</span>
          </button>
        </header>

        {/* Contenido según el estado */}
        <div className="p-3 sm:p-4 overflow-y-auto flex-1 flex flex-col gap-4">
          {state.kind === 'requesting' && (
            <div className="py-12 flex flex-col items-center justify-center gap-4 text-center">
              <div className="w-12 h-12 rounded-full border-4 border-primary/20 border-t-primary animate-spin"></div>
              <div>
                <p className="font-headline-sm text-headline-sm text-on-surface">Conectando con el Tutor IA…</p>
                <p className="font-body-sm text-body-sm text-on-surface-variant mt-1">
                  Enviando partida al motor de análisis para su evaluación posicional.
                </p>
              </div>
            </div>
          )}

          {state.kind === 'polling' && (
            <div className="py-10 flex flex-col items-center justify-center gap-4 text-center">
              <div className="relative flex items-center justify-center">
                <div className="w-16 h-16 rounded-full bg-primary/10 text-primary flex items-center justify-center animate-pulse">
                  <span className="material-symbols-outlined text-[36px]">auto_awesome</span>
                </div>
              </div>
              <div className="max-w-md">
                <p className="font-headline-sm text-headline-sm text-on-surface">
                  {state.status.status === 'processing'
                    ? 'Evaluando jugadas en profundidad…'
                    : 'Análisis en cola de espera…'}
                </p>
                <p className="font-body-sm text-body-sm text-on-surface-variant mt-1">
                  Profundidad: {state.status.depth} capas · Tiempo transcurrido: {state.elapsedSeconds}s
                </p>
              </div>

              {state.elapsedSeconds >= 120 && (
                <div
                  role="status"
                  className="mt-4 p-4 rounded-xl bg-amber-500/10 border border-amber-500/30 text-amber-800 text-left max-w-lg flex items-start gap-3"
                >
                  <span className="material-symbols-outlined text-amber-600 shrink-0">hourglass_top</span>
                  <div>
                    <p className="font-label-lg text-label-lg font-semibold">El análisis sigue en proceso</p>
                    <p className="font-body-sm text-body-sm text-amber-800/90 mt-0.5">
                      Las posiciones complejas requieren más tiempo de cálculo en Stockfish. La ventana puede permanecer
                      abierta mientras finaliza la generación del informe.
                    </p>
                  </div>
                </div>
              )}
            </div>
          )}

          {state.kind === 'failed' && (
            <div className="py-8 flex flex-col items-center justify-center gap-4 text-center">
              <div className="w-14 h-14 rounded-full bg-error-container text-error flex items-center justify-center">
                <span className="material-symbols-outlined text-[32px]">warning</span>
              </div>
              <div className="max-w-md">
                <h3 className="font-headline-sm text-headline-sm text-on-surface">No se pudo completar el análisis</h3>
                <p className="font-body-md text-body-md text-on-surface-variant mt-2">{state.message}</p>
              </div>
              {state.retryable ? (
                <button
                  type="button"
                  onClick={handleRetry}
                  className="mt-2 inline-flex items-center gap-2 px-space-lg py-space-xs rounded-lg bg-primary text-on-primary font-label-lg text-label-lg shadow-sm hover:bg-primary-container transition-colors cursor-pointer"
                >
                  <span className="material-symbols-outlined text-[20px]">refresh</span>
                  Reintentar análisis
                </button>
              ) : (
                <p className="font-body-sm text-body-sm text-on-surface-variant italic">
                  Este resultado no es reintentable automáticamente.
                </p>
              )}
            </div>
          )}

          {state.kind === 'completed' && (
            <CompletedAnalysis
              state={state}
              currentPly={currentPly}
              setCurrentPly={setCurrentPly}
              flipped={flipped}
              setFlipped={setFlipped}
              autoPlaying={autoPlaying}
              setAutoPlaying={setAutoPlaying}
              orientation={orientation}
              getFenAtPly={getFenAtPly}
              getUciAtPly={getUciAtPly}
              getEvalAtPly={getEvalAtPly}
              getClassificationAtPly={getClassificationAtPly}
            />
          )}
        </div>

        {/* Pie */}
        <footer className="px-4 py-2.5 border-t border-outline-variant/30 bg-surface-container-low flex justify-end">
          <button
            type="button"
            onClick={onClose}
            className="px-space-md py-space-xs rounded-lg bg-surface-container-high text-on-surface font-label-lg text-label-lg hover:bg-surface-container-highest transition-colors cursor-pointer"
          >
            Cerrar
          </button>
        </footer>
      </div>
    </div>
  );
}

// --- Subcomponente: vista completada con tablero + panel ---

interface CompletedAnalysisProps {
  state: Extract<ModalState, { kind: 'completed' }>;
  currentPly: number;
  setCurrentPly: (ply: number | ((p: number) => number)) => void;
  flipped: boolean;
  setFlipped: (f: boolean) => void;
  autoPlaying: boolean;
  setAutoPlaying: (a: boolean) => void;
  orientation: Color;
  getFenAtPly: (ply: number) => string;
  getUciAtPly: (ply: number) => string | null;
  getEvalAtPly: (ply: number) => number | null;
  getClassificationAtPly: (ply: number) => AnalysisMoveItem | null;
}

function CompletedAnalysis({
  state,
  currentPly,
  setCurrentPly,
  flipped,
  setFlipped,
  autoPlaying,
  setAutoPlaying,
  orientation,
  getFenAtPly,
  getUciAtPly,
  getEvalAtPly,
  getClassificationAtPly,
}: CompletedAnalysisProps) {
  const moves = state.result.moves ?? [];
  const maxPly = moves.length;
  const currentFen = getFenAtPly(currentPly);
  const currentUci = getUciAtPly(currentPly);
  const currentEval = getEvalAtPly(currentPly);
  const currentMove = getClassificationAtPly(currentPly);

  const cls = currentMove?.classification ? CLASSIFICATION_LABEL[currentMove.classification] : null;

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 lg:gap-5 flex-1 min-h-0">
      {/* Columna izquierda: EvalBar + Tablero */}
      <div className="lg:col-span-7 flex flex-col items-center gap-2">
        <div className="flex gap-2 w-full max-w-[520px] items-stretch">
          <EvalBar evalCp={currentEval} />
          <div className="flex-1">
            <AnalysisBoard fen={currentFen} orientation={orientation} lastMove={currentUci} />
          </div>
        </div>

        {/* Botón girar tablero + badge de jugada actual */}
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={() => setFlipped(!flipped)}
            className="px-space-sm py-space-xs rounded-lg bg-surface-container font-label-md text-label-md text-on-surface hover:bg-surface-container-high transition-colors flex items-center gap-1 shadow-sm cursor-pointer"
          >
            <span className="material-symbols-outlined text-[16px]">autorenew</span>
            Girar tablero
          </button>
          {currentMove && cls && (
            <span
              className={`inline-flex items-center px-2.5 py-0.5 rounded-md text-[12px] font-semibold border ${cls.badge}`}
            >
              {currentMove.san} — {cls.label}
              {currentMove.cpLoss != null && currentMove.cpLoss > 0 && (
                <span className="ml-1.5 font-mono text-[11px] opacity-75">−{currentMove.cpLoss} cp</span>
              )}
            </span>
          )}
        </div>
      </div>

      {/* Columna derecha: Panel de análisis */}
      <div className="lg:col-span-5 flex flex-col gap-3 min-h-0 lg:max-h-[calc(96vh-10rem)]">
        {/* Explicación pedagógica compacta del Tutor */}
        {state.result.explanation && (
          <div className="p-3 rounded-xl bg-surface-container-low border border-outline-variant/30 shadow-sm">
            <div className="flex items-center gap-2 mb-2">
              <div className="w-7 h-7 rounded-lg bg-primary/10 text-primary flex items-center justify-center">
                <span className="material-symbols-outlined text-[18px]">record_voice_over</span>
              </div>
              <h3 className="font-label-lg text-label-lg text-on-surface font-semibold">Tutor IA</h3>
            </div>
            <p className="font-body-sm text-body-sm text-on-surface leading-relaxed line-clamp-3">
              {state.result.explanation}
            </p>
          </div>
        )}

        {/* Resumen compacto blancas vs negras */}
        {state.result.summary && (
          <div className="grid grid-cols-2 gap-2">
            <SummaryCard color="white" summary={state.result.summary.white} />
            <SummaryCard color="black" summary={state.result.summary.black} />
          </div>
        )}

        {/* Lista de jugadas interactiva */}
        {moves.length > 0 && (
          <div className="flex-1 min-h-0 p-3 rounded-xl bg-surface-container-low border border-outline-variant/30 shadow-sm flex flex-col overflow-hidden">
            <h3 className="font-label-sm text-label-sm uppercase tracking-wider text-on-surface-variant mb-2">
              Jugadas
            </h3>
            <MoveList moves={moves} currentPly={currentPly} onSelectPly={(ply) => setCurrentPly(ply)} />
          </div>
        )}

        {/* Controles de navegación */}
        <AnalysisNavigation
          currentPly={currentPly}
          maxPly={maxPly}
          onFirst={() => setCurrentPly(0)}
          onPrev={() => setCurrentPly((p) => Math.max(0, p - 1))}
          onNext={() => setCurrentPly((p) => Math.min(maxPly, p + 1))}
          onLast={() => setCurrentPly(maxPly)}
          autoPlaying={autoPlaying}
          onToggleAutoPlay={() => setAutoPlaying(!autoPlaying)}
        />
      </div>
    </div>
  );
}

// --- Subcomponente: tarjeta de resumen por color ---

import type { MoveScoreSummary } from './types';

function SummaryCard({ color, summary }: { color: 'white' | 'black'; summary: MoveScoreSummary }) {
  const isWhite = color === 'white';
  return (
    <div className="p-3 rounded-xl bg-surface-container-low border border-outline-variant/30 shadow-sm">
      <div className="flex items-center justify-between mb-2">
        <span className="flex items-center gap-1.5 font-label-md text-label-md text-on-surface">
          <span
            className={`w-3 h-3 rounded-full border border-outline ${isWhite ? 'bg-[#fdf6ea]' : 'bg-[#2a170c]'}`}
          ></span>
          {isWhite ? 'Blancas' : 'Negras'}
        </span>
        <span className="font-mono text-[11px] text-on-surface-variant">{summary.averageCpLoss.toFixed(1)} cp</span>
      </div>
      <div className="grid grid-cols-5 gap-1 text-center">
        <StatBadge value={summary.best} label="Mejor" color="text-emerald-600" />
        <StatBadge value={summary.good} label="Buena" color="text-blue-600" />
        <StatBadge value={summary.inaccuracy} label="Imprec." color="text-amber-600" />
        <StatBadge value={summary.mistake} label="Error" color="text-orange-600" />
        <StatBadge value={summary.blunder} label="Grave" color="text-red-600" />
      </div>
    </div>
  );
}

function StatBadge({ value, label, color }: { value: number; label: string; color: string }) {
  return (
    <div className="flex flex-col items-center">
      <span className={`font-headline-sm text-[16px] font-bold ${color}`}>{value}</span>
      <span className="text-[9px] text-on-surface-variant uppercase leading-tight">{label}</span>
    </div>
  );
}
