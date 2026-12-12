interface AnalysisNavigationProps {
  currentPly: number;
  maxPly: number;
  onFirst: () => void;
  onPrev: () => void;
  onNext: () => void;
  onLast: () => void;
  autoPlaying: boolean;
  onToggleAutoPlay: () => void;
}

const NAV_BTN =
  'w-10 h-10 rounded-lg flex items-center justify-center transition-colors cursor-pointer disabled:opacity-30 disabled:cursor-default';

/**
 * Controles de navegación de jugadas: primera, anterior, auto-play, siguiente, última.
 */
export default function AnalysisNavigation({
  currentPly,
  maxPly,
  onFirst,
  onPrev,
  onNext,
  onLast,
  autoPlaying,
  onToggleAutoPlay,
}: AnalysisNavigationProps) {
  const atStart = currentPly <= 0;
  const atEnd = currentPly >= maxPly;

  return (
    <div className="flex items-center justify-center gap-1 py-2 border-t border-outline-variant/30">
      <button
        type="button"
        onClick={onFirst}
        disabled={atStart}
        className={`${NAV_BTN} bg-surface-container-high hover:bg-surface-container-highest text-on-surface`}
        aria-label="Primera jugada"
        title="Primera jugada"
      >
        <span className="material-symbols-outlined text-[22px]">first_page</span>
      </button>
      <button
        type="button"
        onClick={onPrev}
        disabled={atStart}
        className={`${NAV_BTN} bg-surface-container-high hover:bg-surface-container-highest text-on-surface`}
        aria-label="Jugada anterior"
        title="Jugada anterior"
      >
        <span className="material-symbols-outlined text-[22px]">chevron_left</span>
      </button>
      <button
        type="button"
        onClick={onToggleAutoPlay}
        disabled={atEnd && !autoPlaying}
        className={`${NAV_BTN} ${
          autoPlaying
            ? 'bg-primary text-on-primary'
            : 'bg-surface-container-high hover:bg-surface-container-highest text-on-surface'
        }`}
        aria-label={autoPlaying ? 'Pausar reproducción' : 'Reproducir automáticamente'}
        title={autoPlaying ? 'Pausar' : 'Reproducir'}
      >
        <span className="material-symbols-outlined text-[22px]">
          {autoPlaying ? 'pause' : 'play_arrow'}
        </span>
      </button>
      <button
        type="button"
        onClick={onNext}
        disabled={atEnd}
        className={`${NAV_BTN} bg-surface-container-high hover:bg-surface-container-highest text-on-surface`}
        aria-label="Jugada siguiente"
        title="Jugada siguiente"
      >
        <span className="material-symbols-outlined text-[22px]">chevron_right</span>
      </button>
      <button
        type="button"
        onClick={onLast}
        disabled={atEnd}
        className={`${NAV_BTN} bg-surface-container-high hover:bg-surface-container-highest text-on-surface`}
        aria-label="Última jugada"
        title="Última jugada"
      >
        <span className="material-symbols-outlined text-[22px]">last_page</span>
      </button>
    </div>
  );
}
