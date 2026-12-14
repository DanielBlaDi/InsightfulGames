import { useEffect, useRef, useState } from 'react';
import { importPgn, PGN_MAX_BYTES } from './api';

interface ImportPgnModalProps {
  onClose: () => void;
  /** Partida creada: el historial se recarga y se puede pedir su análisis. */
  onImported: (gameId: string) => void;
  onUnauthenticated: () => void;
}

type Phase =
  | { kind: 'editing'; error: string | null }
  | { kind: 'sending' };

/**
 * Importar una partida en PGN (P4, interoperabilidad): pegar el texto o elegir un archivo .pgn
 * exportado de Lichess, Chess.com u otra herramienta. La partida importada queda terminada,
 * se puede analizar con el Tutor y no cambia tus estadísticas.
 */
export default function ImportPgnModal({ onClose, onImported, onUnauthenticated }: ImportPgnModalProps) {
  const [text, setText] = useState('');
  const [visibility, setVisibility] = useState<'private' | 'shared'>('private');
  const [phase, setPhase] = useState<Phase>({ kind: 'editing', error: null });
  const retry = useRef<{ text: string; visibility: 'private' | 'shared'; key: string } | null>(null);

  useEffect(() => {
    const handleKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', handleKey);
    return () => window.removeEventListener('keydown', handleKey);
  }, [onClose]);

  const tooLarge = new TextEncoder().encode(text).length > PGN_MAX_BYTES;

  const onFile = async (file: File | undefined) => {
    if (!file) return;
    if (file.size > PGN_MAX_BYTES) {
      setPhase({ kind: 'editing', error: 'El archivo supera el máximo de 64 KB.' });
      return;
    }
    setText(await file.text());
    setPhase({ kind: 'editing', error: null });
  };

  const submit = async () => {
    if (!text.trim() || tooLarge) return;
    if (retry.current?.text !== text || retry.current.visibility !== visibility) {
      retry.current = { text, visibility, key: crypto.randomUUID() };
    }
    setPhase({ kind: 'sending' });
    const res = await importPgn(text, visibility, { idempotencyKey: retry.current.key });
    if (res.kind === 'ok') {
      onImported(res.gameId);
    } else if (res.kind === 'unauthenticated') {
      onUnauthenticated();
    } else if (res.kind === 'invalid') {
      setPhase({ kind: 'editing', error: res.message });
    } else {
      setPhase({ kind: 'editing', error: 'El servicio no respondió. Intenta de nuevo en unos segundos.' });
    }
  };

  const sending = phase.kind === 'sending';
  const error = phase.kind === 'editing' ? phase.error : null;

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="import-pgn-title"
      className="fixed inset-0 z-50 flex items-center justify-center p-3 sm:p-6 bg-black/60 backdrop-blur-sm overflow-y-auto"
    >
      <div className="relative w-full max-w-2xl bg-surface rounded-2xl shadow-2xl border border-outline-variant/40 overflow-hidden flex flex-col my-auto">
        <header className="px-5 py-4 border-b border-outline-variant/30 bg-surface-container-low flex items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-primary/10 text-primary flex items-center justify-center">
              <span className="material-symbols-outlined text-[24px]">upload_file</span>
            </div>
            <div>
              <h2 id="import-pgn-title" className="font-headline-sm text-headline-sm text-on-surface">
                Importar partida (PGN)
              </h2>
              <p className="font-body-sm text-body-sm text-on-surface-variant">
                Desde Lichess, Chess.com u otra herramienta. No cambia tus estadísticas.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Cerrar"
            className="w-9 h-9 rounded-lg hover:bg-surface-container-high flex items-center justify-center cursor-pointer"
          >
            <span className="material-symbols-outlined">close</span>
          </button>
        </header>

        <div className="p-5 flex flex-col gap-space-sm">
          <label className="flex flex-col gap-1">
            <span className="font-label-md text-label-md text-on-surface">Texto PGN</span>
            <textarea
              value={text}
              onChange={(e) => {
                setText(e.target.value);
                if (error) setPhase({ kind: 'editing', error: null });
              }}
              rows={10}
              spellCheck={false}
              placeholder={'[Event "Partida amistosa"]\n[White "Ana"]\n[Black "Beto"]\n[Result "1-0"]\n\n1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0'}
              className="w-full rounded-lg border border-outline-variant/50 bg-surface-container-lowest p-3 font-mono text-[13px] text-on-surface focus:outline-none focus:ring-2 focus:ring-primary/40"
            />
          </label>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <label className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-surface-container-high text-on-surface font-label-md text-label-md cursor-pointer hover:bg-surface-container-highest">
              <span className="material-symbols-outlined text-[18px]">folder_open</span>
              Elegir archivo .pgn
              <input
                type="file"
                accept=".pgn,application/x-chess-pgn,text/plain"
                className="sr-only"
                onChange={(e) => void onFile(e.target.files?.[0])}
              />
            </label>

            <label className="inline-flex items-center gap-2 font-body-sm text-body-sm text-on-surface-variant">
              Visibilidad
              <select
                value={visibility}
                onChange={(e) => setVisibility(e.target.value === 'shared' ? 'shared' : 'private')}
                className="rounded-lg border border-outline-variant/50 bg-surface-container-lowest px-2 py-1 text-on-surface"
              >
                <option value="private">Privada</option>
                <option value="shared">Compartida</option>
              </select>
            </label>
          </div>

          {tooLarge && (
            <p role="alert" className="font-body-sm text-body-sm text-rose-700">
              El PGN supera el máximo de 64 KB.
            </p>
          )}
          {error && (
            <p role="alert" className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/20 font-body-sm text-body-sm text-rose-700">
              {error}
            </p>
          )}
        </div>

        <footer className="px-5 py-4 border-t border-outline-variant/30 bg-surface-container-low flex justify-end gap-2">
          <button
            type="button"
            onClick={onClose}
            className="px-space-md py-space-xs rounded-lg text-on-surface font-label-lg text-label-lg hover:bg-surface-container-high cursor-pointer"
          >
            Cancelar
          </button>
          <button
            type="button"
            disabled={sending || !text.trim() || tooLarge}
            onClick={() => void submit()}
            className="inline-flex items-center gap-2 px-space-md py-space-xs rounded-lg bg-primary text-on-primary font-label-lg text-label-lg shadow-sm hover:bg-primary-container transition-colors cursor-pointer disabled:opacity-60"
          >
            <span className="material-symbols-outlined text-[18px]">{sending ? 'sync' : 'upload'}</span>
            {sending ? 'Importando…' : 'Importar'}
          </button>
        </footer>
      </div>
    </div>
  );
}
