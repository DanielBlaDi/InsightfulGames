import { useMemo } from 'react';
import ChessSquare from '../game/ChessSquare';
import { FILES, parseFen, squareName } from '../game/fen';
import type { Color } from '../game/types';

const INDEXES = [0, 1, 2, 3, 4, 5, 6, 7];

interface AnalysisBoardProps {
  fen: string;
  orientation: Color;
  /** UCI de la última jugada para resaltarla (ej. "e2e4"). */
  lastMove?: string | null;
}

/**
 * Tablero de solo lectura para la vista de análisis.
 * Reutiliza ChessSquare y PieceGlyph pero sin interacción de movimiento.
 */
export default function AnalysisBoard({ fen, orientation, lastMove = null }: AnalysisBoardProps) {
  const grid = useMemo(() => parseFen(fen), [fen]);
  const order = orientation === 'white' ? INDEXES : [...INDEXES].reverse();
  const lastFrom = lastMove?.slice(0, 2);
  const lastTo = lastMove?.slice(2, 4);

  return (
    <div className="p-2 sm:p-3 rounded-2xl bg-[#52331c] shadow-[0_16px_36px_rgba(40,16,6,0.35)] border border-[#784c2b] w-full">
      <div
        className="relative aspect-square grid grid-cols-8 grid-rows-8 border-2 border-[#3b1f0d] rounded-lg overflow-hidden shadow-inner select-none"
        style={{ containerType: 'inline-size' }}
      >
        {order.map((rankIndex, row) =>
          order.map((fileIndex, column) => {
            const square = squareName(fileIndex, rankIndex);
            return (
              <ChessSquare
                key={square}
                square={square}
                light={(fileIndex + rankIndex) % 2 === 0}
                piece={grid[rankIndex][fileIndex]}
                selected={false}
                legalTarget={false}
                lastMove={square === lastFrom || square === lastTo}
                interactive={false}
                fileLabel={row === 7 ? FILES[fileIndex] : undefined}
                rankLabel={column === 0 ? String(8 - rankIndex) : undefined}
                onClick={() => {}}
              />
            );
          }),
        )}
      </div>
    </div>
  );
}
