import { apiUrl } from '../game/config';
import type { GamesPage, GameSummary } from './types';

export type HistoryResult =
  | { kind: 'ok'; page: GamesPage }
  | { kind: 'unauthenticated' }
  | { kind: 'unavailable' };

function isGameSummary(val: unknown): val is GameSummary {
  if (typeof val !== 'object' || val === null) return false;
  const v = val as Record<string, unknown>;
  return typeof v.gameId === 'string' && typeof v.mode === 'string' && typeof v.status === 'string';
}

function isGamesPage(val: unknown): val is GamesPage {
  if (typeof val !== 'object' || val === null) return false;
  const v = val as Record<string, unknown>;
  return Array.isArray(v.items) && v.items.every(isGameSummary);
}

/**
 * Pide GET /api/games con la cookie de sesión (sección 4.2 y 5.4.2).
 * Paginación de 20 elementos por página con cursor en base64url.
 */
export async function fetchGameHistory(
  cursor?: string | null,
  limit = 20,
  fetchFn: typeof fetch = fetch
): Promise<HistoryResult> {
  try {
    const params = new URLSearchParams({ limit: String(limit) });
    if (cursor) params.set('cursor', cursor);

    const res = await fetchFn(apiUrl(`/games?${params.toString()}`), {
      credentials: 'same-origin',
      headers: { Accept: 'application/json' },
    });

    if (res.status === 401) return { kind: 'unauthenticated' };
    if (!res.ok) return { kind: 'unavailable' };

    const body: unknown = await res.json().catch(() => null);
    if (!isGamesPage(body)) return { kind: 'unavailable' };

    return { kind: 'ok', page: body };
  } catch {
    return { kind: 'unavailable' };
  }
}


export type ImportResult =
  | { kind: 'ok'; gameId: string }
  | { kind: 'invalid'; message: string }
  | { kind: 'unauthenticated' }
  | { kind: 'unavailable' };

/** Tamaño máximo del PGN que acepta el gateway (PGN_MAX_BYTES). */
export const PGN_MAX_BYTES = 64 * 1024;

/**
 * POST /api/games/import (P4, interoperabilidad PGN). El gateway interpreta el PGN y Game Logic
 * revalida cada jugada. Un 400 trae el motivo en error.message (jugada ilegal, sin resultado, etc.).
 */
export async function importPgn(
  pgn: string,
  visibility: 'private' | 'shared' = 'private',
  options: { fetchFn?: typeof fetch; idempotencyKey?: string } = {},
): Promise<ImportResult> {
  try {
    const { fetchFn = fetch, idempotencyKey } = options;
    const res = await fetchFn(apiUrl('/games/import'), {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        Accept: 'application/json',
        ...(idempotencyKey && { 'Idempotency-Key': idempotencyKey }),
      },
      body: JSON.stringify({ pgn, visibility }),
    });
    const body: unknown = await res.json().catch(() => null);
    const record = typeof body === 'object' && body !== null ? (body as Record<string, unknown>) : null;

    if (res.status === 401) return { kind: 'unauthenticated' };
    if (res.status === 400 || res.status === 409 || res.status === 422) {
      const error = record && typeof record.error === 'object' && record.error !== null
        ? (record.error as Record<string, unknown>)
        : null;
      const message = typeof error?.message === 'string' ? error.message : 'El PGN no es válido.';
      return { kind: 'invalid', message };
    }
    if (!res.ok || typeof record?.gameId !== 'string') return { kind: 'unavailable' };
    return { kind: 'ok', gameId: record.gameId };
  } catch {
    return { kind: 'unavailable' };
  }
}

/** URL de descarga del PGN de una partida (GET /api/games/{id}/pgn, adjunto). */
export function pgnDownloadUrl(gameId: string): string {
  return apiUrl(`/games/${encodeURIComponent(gameId)}/pgn`);
}
