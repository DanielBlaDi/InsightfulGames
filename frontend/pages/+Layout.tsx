import type { ReactNode } from 'react';
import './tailwind.css';

// Layout raíz compartido por todas las páginas (SPA y SSR) para inyectar los estilos y fuentes
// compilados localmente por Vite.
export default function Layout({ children }: { children: ReactNode }) {
  return <>{children}</>;
}
