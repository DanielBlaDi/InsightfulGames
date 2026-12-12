import { useEffect, useRef } from 'react';
import type { AnalysisMoveItem } from './types';

const CLASSIFICATION_COLORS: Record<string, string> = {
  best: 'bg-emerald-500/15 border-emerald-500/30',
  good: 'bg-blue-500/15 border-blue-500/30',
  inaccuracy: 'bg-amber-500/15 border-amber-500/30',
  mistake: 'bg-orange-500/15 border-orange-500/30',
  blunder: 'bg-red-500/15 border-red-500/30',
  book: 'bg-purple-500/15 border-purple-500/30',
};

const CLASSIFICATION_DOT: Record<string, string> = {
  best: 'bg-emerald-500',
  good: 'bg-blue-500',
  inaccuracy: 'bg-amber-500',
  mistake: 'bg-orange-500',
  blunder: 'bg-red-500',
  book: 'bg-purple-500',
};

interface MoveListProps {
  moves: AnalysisMoveItem[];
  /** Ply actualmente seleccionado (0 = posición inicial, antes de cualquier jugada). */
  currentPly: number;
  onSelectPly: (ply: number) => void;
}

interface MoveRound {
  number: number;
  white?: AnalysisMoveItem;
  black?: AnalysisMoveItem;
}

function groupIntoRounds(moves: AnalysisMoveItem[]): MoveRound[] {
  const rounds: MoveRound[] = [];
  for (const m of moves) {
    const roundNum = Math.floor((m.ply - 1) / 2) + 1;
    const existing = rounds.find((r) => r.number === roundNum);
    if (existing) {
      if (m.color === 'white') existing.white = m;
      else existing.black = m;
    } else {
      rounds.push({
        number: roundNum,
        ...(m.color === 'white' ? { white: m } : { black: m }),
      });
    }
  }
  return rounds;
}

function MoveCell({
  move,
  isActive,
  onClick,
}: {
  move: AnalysisMoveItem | undefined;
  isActive: boolean;
  onClick: () => void;
}) {
  if (!move) {
    return <span className="px-2 py-1.5" />;
  }

  const cls = move.classification;
  const dotColor = cls ? CLASSIFICATION_DOT[cls] : undefined;
  const activeBg = cls && CLASSIFICATION_COLORS[cls] ? CLASSIFICATION_COLORS[cls] : 'bg-primary/15 border-primary/30';

  return (
    <button
      type="button"
      onClick={onClick}
      className={`px-2 py-1.5 rounded-md text-left font-mono text-[13px] font-semibold transition-colors cursor-pointer flex items-center gap-1.5 ${
        isActive
          ? `${activeBg} border text-on-surface`
          : 'text-on-surface hover:bg-surface-container-high border border-transparent'
      }`}
      title={move.san}
    >
      {dotColor && (
        <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotColor}`} />
      )}
      <span>{move.san}</span>
    </button>
  );
}

/**
 * Lista interactiva de jugadas del análisis, agrupadas por rondas.
 * La jugada seleccionada se resalta con el color de su clasificación.
 */
export default function MoveList({ moves, currentPly, onSelectPly }: MoveListProps) {
  const rounds = groupIntoRounds(moves);
  const activeRef = useRef<HTMLButtonElement | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  // Scroll automático a la jugada activa
  useEffect(() => {
    if (activeRef.current && containerRef.current) {
      const container = containerRef.current;
      const el = activeRef.current;
      const elTop = el.offsetTop - container.offsetTop;
      const elBottom = elTop + el.offsetHeight;
      const viewTop = container.scrollTop;
      const viewBottom = viewTop + container.clientHeight;

      if (elTop < viewTop) {
        container.scrollTop = elTop - 8;
      } else if (elBottom > viewBottom) {
        container.scrollTop = elBottom - container.clientHeight + 8;
      }
    }
  }, [currentPly]);

  return (
    <div ref={containerRef} className="overflow-y-auto flex-1 min-h-0">
      <div className="flex flex-col gap-0.5 pr-1">
        {rounds.map((round) => {
          const whiteActive = round.white?.ply === currentPly;
          const blackActive = round.black?.ply === currentPly;

          return (
            <div key={round.number} className="grid grid-cols-[2rem_1fr_1fr] items-center gap-0.5">
              <span className="text-[12px] font-mono text-on-surface-variant text-right pr-1">
                {round.number}.
              </span>
              <div ref={whiteActive ? (el) => { activeRef.current = el?.querySelector('button') ?? null; } : undefined}>
                <MoveCell
                  move={round.white}
                  isActive={whiteActive}
                  onClick={() => round.white && onSelectPly(round.white.ply)}
                />
              </div>
              <div ref={blackActive ? (el) => { activeRef.current = el?.querySelector('button') ?? null; } : undefined}>
                <MoveCell
                  move={round.black}
                  isActive={blackActive}
                  onClick={() => round.black && onSelectPly(round.black.ply)}
                />
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}
