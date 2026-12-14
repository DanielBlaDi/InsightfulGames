# Tailwind CSS y fuentes compiladas en local
## Cambios realizados

- Dependencias (package.json y package-lock.json):
  Instalados en devDependencies: @tailwindcss/vite, @tailwindcss/forms, @fontsource/playfair-display, @fontsource/plus-jakarta-sans y material-symbols.
- Configuración de Vite (vite.config.ts):
  Registrado el plugin tailwindcss() junto a react() y vike().
- Tema y fuentes locales (pages/tailwind.css y pages/+Layout.tsx):
  Migrados todos los tokens de diseño (colores, radios, espaciados, familias tipográficas y tamaños de fuente) desde el antiguo tailwindConfig.ts al bloque @theme de Tailwind v4.
  Activado @plugin "@tailwindcss/forms"; y @custom-variant dark (&:where(.dark, .dark *));.
  Importadas localmente las fuentes Playfair Display (600, 700, 600-italic), Plus Jakarta Sans (400, 500, 600, 700) y Material Symbols Outlined desde pages/tailwind.css, cargadas globalmente mediante pages/+Layout.tsx.
- Limpieza del <head> (pages/+Head.tsx):
  Eliminados el <script> de cdn.tailwindcss.com, el <script id="tailwind-config"> inline y los <link> externos a fonts.googleapis.com / fonts.gstatic.com.
  Eliminado pages/tailwindConfig.ts.
- Pruebas (server/server.test.js):
  Actualizada la verificación de / para comprobar que el HTML incluye <link rel="stylesheet" href="/assets/...css"> y no contiene cdn.tailwindcss.com.
