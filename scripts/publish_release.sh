#!/usr/bin/env bash
# Publica los ejecutables en la Release de GitHub.
# Variables: GH_TOKEN, VERSION, TAG, GITHUB_SHA (las pone el workflow release.yml).
#
# Si falta algún asset (p. ej. el runner de macOS arm64 no llegó a asignarse),
# publica los que haya, avisa con ::warning y termina con éxito: al relanzar el
# workflow se vuelven a subir todos con --clobber.
set -euo pipefail

assets_dir="${1:-assets}"
TAG="${TAG:-v${VERSION}}"
: "${GITHUB_SHA:=main}"

echo "Contenido de ${assets_dir}:"
ls -la "$assets_dir" 2>/dev/null || true

missing=0
for ext in Windows.exe Mac.zip MacIntel.zip; do
  f="${assets_dir}/Mctracker-${VERSION}-${ext}"
  if [ -s "$f" ]; then
    echo "OK  ${f}"
  else
    echo "FALTA ${f}"
    missing=$((missing + 1))
  fi
done

if ! compgen -G "${assets_dir}/Mctracker-*" >/dev/null; then
  echo "No hay ningún ejecutable que publicar en ${assets_dir}"
  exit 1
fi

if [ "$missing" -gt 0 ]; then
  echo "::warning title=Faltan ${missing} ejecutable(s)::No se construyeron todos los archivos (suele ser la cola de runners de macOS arm64). Se publica lo que hay; vuelve a lanzar el workflow («Publicar ejecutables (Release)») para completar la Release con --clobber."
fi

notes=$(cat <<EOF
Ejecutables autocontenidos de **mctracker ${VERSION}** (no hace falta instalar Python).

| Sistema | Archivo | Cómo se usa |
| --- | --- | --- |
| Windows | \`Mctracker-${VERSION}-Windows.exe\` | Doble clic → menú interactivo (sin escribir comandos) |
| macOS (Apple Silicon) | \`Mctracker-${VERSION}-Mac.zip\` | Descomprimir, \`chmod +x Mctracker-${VERSION}-Mac\` y ejecutar (sin argumentos abre el menú) |
| macOS (Intel) | \`Mctracker-${VERSION}-MacIntel.zip\` | Descomprimir, \`chmod +x Mctracker-${VERSION}-MacIntel\` y ejecutar (sin argumentos abre el menú) |

**Menú interactivo dentro del ejecutable**: al abrirlo sin argumentos aparece una lista numerada
(Inicializar · Escanear · Vigilar cada 2 min · Buscar jugador · Ver servidores · Ver jugadores ·
Resumen · Abrir la web local · Consultar un servidor · Salir). Eliges un número, pulsas Enter y
vuelve al menú. Todos los comandos también funcionan escribiéndolos, si lo prefieres.

> En macOS puede aparecer un aviso de Gatekeeper (el binario no está firmado): clic derecho → **Abrir**,
> o \`xattr -dr com.apple.quarantine Mctracker-${VERSION}-Mac\`.

Comandos de ejemplo:

\`\`\`bash
mctracker init                  # crea data/ y un servers.txt de ejemplo
mctracker scan --watch          # escanea cada 2 minutos
mctracker find Bobycraft        # busca a un jugador
mctracker serve --port 8000     # abre la web local
\`\`\`

Página del proyecto: https://isacrack.github.io/mctracker/

Versión canónica (pip): \`pip install git+https://github.com/Isacrack/mctracker.git\`
EOF
)

# La API de Releases a veces devuelve HTTP 500 aunque la operación se aplique:
# se comprueba el resultado real en vez de fiarse del código de salida.
release_exists() {
  gh release view "$TAG" --json tagName >/dev/null 2>&1
}

if release_exists; then
  echo "La Release ${TAG} ya existe: se actualizan los archivos."
else
  echo "Creando la Release ${TAG}…"
  gh release create "$TAG" "${assets_dir}"/Mctracker-* \
    --target "$GITHUB_SHA" \
    --title "Mctracker ${VERSION}" \
    --notes "$notes" || echo "aviso: 'gh release create' devolvió error; se comprueba si la Release existe igualmente"
  for _ in 1 2 3 4 5 6; do
    release_exists && break
    sleep 3
  done
  if ! release_exists; then
    echo "No se pudo crear la Release ${TAG}"
    exit 1
  fi
fi

# Asegura que están todos los archivos disponibles (y actualiza los existentes).
for attempt in 1 2 3; do
  if gh release upload "$TAG" "${assets_dir}"/Mctracker-* --clobber; then
    break
  fi
  echo "aviso: fallo al subir los archivos (intento ${attempt}); reintentando…"
  sleep 5
done

gh release edit "$TAG" --title "Mctracker ${VERSION}" --notes "$notes" || true

echo "Release publicada: ${TAG}"
gh release view "$TAG" --json url,assets --jq '{url, assets: [.assets[].name]}' || true
