import { useEffect, useState } from 'react';
import { deleteAccount, fetchProfile, loginUrl } from '../auth/session';
import type { Profile } from '../auth/session';
import AccountNav from '../components/AccountNav';

export const PROFILE_PATH = '/perfil';

type ProfileState =
  | { kind: 'loading' }
  | { kind: 'ok'; profile: Profile }
  | { kind: 'not_found' }
  | { kind: 'unavailable' }
  | { kind: 'redirecting' };

function formatDate(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat('es', { dateStyle: 'long' }).format(date);
}

function Field({ label, value, mono = false }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex flex-col gap-1 py-space-sm border-b border-outline-variant/30 last:border-b-0">
      <dt className="font-label-sm text-label-sm uppercase tracking-wider text-on-surface-variant">{label}</dt>
      <dd className={`text-on-surface break-all ${mono ? 'font-mono text-body-sm' : 'font-body-lg text-body-lg'}`}>{value}</dd>
    </div>
  );
}

function Notice({ icon, title, text, onRetry }: { icon: string; title: string; text: string; onRetry: () => void }) {
  return (
    <div
      role="alert"
      className="p-space-lg rounded-2xl bg-surface-container-low border border-outline-variant/30 text-center flex flex-col items-center gap-space-sm"
    >
      <span className="material-symbols-outlined text-[40px] text-on-surface-variant" aria-hidden="true">
        {icon}
      </span>
      <p className="font-headline-sm text-headline-sm text-on-surface">{title}</p>
      <p className="font-body-md text-body-md text-on-surface-variant">{text}</p>
      <button
        type="button"
        onClick={onRetry}
        className="px-space-md py-space-xs rounded-lg bg-primary text-on-primary font-label-lg text-label-lg shadow-sm hover:bg-primary-container transition-colors cursor-pointer"
      >
        Reintentar
      </button>
    </div>
  );
}

/**
 * Zona de peligro de /perfil: borra la cuenta con DELETE /api/auth/account (saga en el gateway).
 * Confirmación en dos pasos; 204 → la cookie ya no existe y se vuelve al inicio; 401 → login;
 * 503 u otros → aviso con reintento (la cuenta sigue existiendo: los borrados son idempotentes).
 */
function DeleteAccountSection() {
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [failed, setFailed] = useState(false);

  const handleDelete = async () => {
    setDeleting(true);
    setFailed(false);
    const result = await deleteAccount();
    if (result.kind === 'ok') {
      // El gateway borró la cookie: ninguna vista con sesión sirve ya de nada.
      window.location.assign('/');
    } else if (result.kind === 'unauthenticated') {
      window.location.replace(loginUrl(PROFILE_PATH));
    } else {
      setDeleting(false);
      setFailed(true);
    }
  };

  if (!confirming) {
    return (
      <section className="p-space-md rounded-2xl border border-error/40 bg-surface-container-low flex flex-col gap-space-xs">
        <h2 className="font-headline-sm text-headline-sm text-error">Zona de peligro</h2>
        <p className="font-body-md text-body-md text-on-surface-variant">
          Borrar la cuenta elimina tu perfil, tus estadísticas y tus partidas. No se puede deshacer.
        </p>
        {failed && (
          <p role="alert" className="font-body-sm text-body-sm text-error">
            No se pudo borrar la cuenta: algún servicio no respondió y tu cuenta sigue existiendo. Inténtalo de nuevo.
          </p>
        )}
        <div className="pt-space-xs">
          <button
            type="button"
            onClick={() => {
              setFailed(false);
              setConfirming(true);
            }}
            className="inline-flex items-center gap-space-xs px-space-md py-space-xs rounded-lg bg-error-container text-on-error-container font-label-lg text-label-lg hover:bg-error transition-colors cursor-pointer"
          >
            <span className="material-symbols-outlined text-[20px]" aria-hidden="true">
              delete
            </span>
            Borrar cuenta
          </button>
        </div>
      </section>
    );
  }

  return (
    <section
      role="alertdialog"
      aria-labelledby="delete-account-title"
      className="p-space-md rounded-2xl border border-error bg-error-container/40 flex flex-col gap-space-sm"
    >
      <h2 id="delete-account-title" className="font-headline-sm text-headline-sm text-error">
        ¿Borrar tu cuenta?
      </h2>
      <p className="font-body-md text-body-md text-on-surface">
        Se perderán tu perfil, tus estadísticas y tus partidas. Esta acción no se puede deshacer.
      </p>
      <div className="flex flex-wrap gap-space-xs pt-space-xs">
        <button
          type="button"
          onClick={handleDelete}
          disabled={deleting}
          className="inline-flex items-center gap-space-xs px-space-md py-space-xs rounded-lg bg-error text-on-error font-label-lg text-label-lg shadow-sm hover:brightness-110 transition-[filter] cursor-pointer disabled:opacity-60"
        >
          <span className="material-symbols-outlined text-[20px]" aria-hidden="true">
            delete
          </span>
          {deleting ? 'Borrando…' : 'Sí, borrar mi cuenta'}
        </button>
        <button
          type="button"
          onClick={() => setConfirming(false)}
          disabled={deleting}
          className="inline-flex items-center px-space-md py-space-xs rounded-lg bg-surface-container-high text-on-surface font-label-lg text-label-lg hover:bg-surface-container-highest transition-colors cursor-pointer disabled:opacity-60"
        >
          Cancelar
        </button>
      </div>
    </section>
  );
}

/**
 * /perfil: aplicación de una sola página (ssr: false). Pide GET /api/profile/me con la cookie de
 * sesión. 401 → login con next=/perfil; 404 → la sesión es válida pero el perfil aún no existe
 * (nace con user.registered, de forma asíncrona); 503 u otros → aviso con reintento.
 */
export default function ProfilePage() {
  const [state, setState] = useState<ProfileState>({ kind: 'loading' });

  // Cada reintento sube `attempt` y vuelve a pedir el perfil.
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    void fetchProfile().then((result) => {
      if (!active) return;
      if (result.kind === 'unauthenticated') {
        setState({ kind: 'redirecting' });
        window.location.replace(loginUrl(PROFILE_PATH));
      } else {
        setState(result);
      }
    });
    return () => {
      active = false;
    };
  }, [attempt]);

  const retry = () => {
    setState({ kind: 'loading' });
    setAttempt((n) => n + 1);
  };

  return (
    <div className="w-full min-h-screen bg-background font-body-md text-on-surface antialiased">
      <AccountNav current="perfil" />
      <main className="px-gutter-mobile md:px-margin py-space-xl">
        <div className="max-w-3xl mx-auto flex flex-col gap-space-lg">
          <header className="flex flex-col gap-space-xs">
            <span className="font-label-sm text-label-sm uppercase tracking-widest text-primary">Tu cuenta</span>
            <h1 className="font-headline-lg text-headline-lg text-on-surface">Mi perfil</h1>
          </header>

          {(state.kind === 'loading' || state.kind === 'redirecting') && (
            <p role="status" className="font-body-md text-body-md text-on-surface-variant">
              {state.kind === 'loading' ? 'Cargando tu perfil…' : 'Tu sesión venció. Te llevamos al inicio de sesión…'}
            </p>
          )}

          {state.kind === 'ok' && (
            <section className="p-space-md rounded-2xl bg-surface-container-low border border-outline-variant/30 shadow-sm flex flex-col gap-space-md">
              <div className="flex items-center gap-space-md">
                <div className="w-14 h-14 rounded-full bg-primary flex items-center justify-center text-on-primary" aria-hidden="true">
                  <span className="material-symbols-outlined text-[32px]">person</span>
                </div>
                <p className="font-headline-md text-headline-md text-on-surface break-all">{state.profile.username}</p>
              </div>
              <dl>
                <Field label="Nombre de usuario" value={state.profile.username} />
                <Field label="Miembro desde" value={formatDate(state.profile.createdAt)} />
                <Field label="Identificador" value={state.profile.userId} mono />
              </dl>
              <div className="flex flex-wrap gap-space-xs pt-space-xs">
                <a
                  href="/estadisticas"
                  className="inline-flex items-center gap-space-xs px-space-md py-space-xs rounded-lg bg-primary text-on-primary font-label-lg text-label-lg shadow-sm hover:bg-primary-container transition-colors"
                >
                  <span className="material-symbols-outlined text-[20px]" aria-hidden="true">
                    bar_chart
                  </span>
                  Ver mis estadísticas
                </a>
                <a
                  href="/historial"
                  className="inline-flex items-center gap-space-xs px-space-md py-space-xs rounded-lg bg-surface-container-high text-on-surface font-label-lg text-label-lg hover:bg-surface-container-highest transition-colors"
                >
                  <span className="material-symbols-outlined text-[20px]" aria-hidden="true">
                    history
                  </span>
                  Ver historial de partidas
                </a>
              </div>
            </section>
          )}

          {state.kind === 'ok' && <DeleteAccountSection />}

          {state.kind === 'not_found' && (
            <Notice
              icon="hourglass_empty"
              title="Tu perfil todavía no está disponible"
              text="Tu sesión es válida, pero el perfil se está creando. Vuelve a intentarlo en unos segundos."
              onRetry={retry}
            />
          )}

          {state.kind === 'unavailable' && (
            <Notice
              icon="cloud_off"
              title="No disponible en este momento"
              text="El servicio de perfiles no respondió. Tu sesión sigue activa."
              onRetry={retry}
            />
          )}
        </div>
      </main>
    </div>
  );
}
