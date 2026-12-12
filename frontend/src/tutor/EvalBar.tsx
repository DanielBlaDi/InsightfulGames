interface EvalBarProps {
  /** Evaluación en centipawns desde la perspectiva de blancas. null = posición equilibrada. */
  evalCp: number | null;
}

/**
 * Barra vertical de evaluación estilo chess.com.
 * La proporción blanca/negra refleja la ventaja de cada color.
 */
export default function EvalBar({ evalCp }: EvalBarProps) {
  const cp = evalCp ?? 0;
  // Sigmoid-like: ±500 cp ≈ 0–100%, con clamp en 5–95% para siempre mostrar algo de ambos colores.
  const whitePercent = Math.min(95, Math.max(5, 50 + cp / 10));
  const absVal = Math.abs(cp);
  const displayValue = absVal >= 100 ? (cp / 100).toFixed(1) : (cp / 100).toFixed(2);
  const isWhiteAdvantage = cp >= 0;

  return (
    <div
      className="w-7 shrink-0 rounded-md overflow-hidden border border-outline-variant/40 flex flex-col relative"
      aria-label={`Evaluación: ${isWhiteAdvantage ? '+' : ''}${displayValue}`}
      role="meter"
      aria-valuenow={cp}
    >
      {/* Zona negra (arriba) */}
      <div
        className="bg-[#2a170c] transition-all duration-500 ease-out"
        style={{ height: `${100 - whitePercent}%` }}
      />
      {/* Zona blanca (abajo) */}
      <div className="bg-[#f0d9b5] transition-all duration-500 ease-out flex-1" />
      {/* Valor numérico */}
      <span
        className={`absolute left-1/2 -translate-x-1/2 text-[10px] font-mono font-bold leading-none ${
          isWhiteAdvantage ? 'bottom-1 text-[#2a170c]' : 'top-1 text-[#f0d9b5]'
        }`}
      >
        {isWhiteAdvantage ? '+' : ''}
        {displayValue}
      </span>
    </div>
  );
}
