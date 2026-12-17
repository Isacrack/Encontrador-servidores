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
  f="${assets_dir}/Mctracker${VERSION}${ext}"
  if [ -s "$f" ]; then
    echo "OK  ${f}"
  else
    echo "FALTA ${f}"
    missing=$((missing + 1))
  fi
done

if ! compgen -G "${assets_dir}/Mctracker*" >/dev/null; then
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
| Windows | \`Mctracker${VERSION}Windows.exe\` | Doble clic o \`Mctracker${VERSION}Windows.exe --help\` en PowerShell/CMD |
| macOS (Apple Silicon) | \`Mctracker${VERSION}Mac.zip\` | Descomprimir, \`chmod +x Mctracker${VERSION}Mac\` y ejecutar |
| macOS (Intel) | \`Mctracker${VERSION}MacIntel.zip\` | Descomprimir, \`chmod +x Mctracker${VERSION}MacIntel\` y ejecutar |

> En macOS puede aparecer un aviso de Gatekeeper (el binario no está firmado): clic derecho → **Abrir**,
> o \`xattr -dr com.apple.quarantine Mctracker${VERSION}Mac\`.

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

if gh release view "$TAG" >/dev/null 2>&1; then
  echo "La Release ${TAG} ya existe: se actualizan los archivos."
  gh release upload "$TAG" "${assets_dir}"/Mctracker* --clobber
  gh release edit "$TAG" --title "Mctracker ${VERSION}" --notes "$notes" >/dev/null
else
  gh release create "$TAG" "${assets_dir}"/Mctracker* \
    --target "$GITHUB_SHA" \
    --title "Mctracker ${VERSION}" \
    --notes "$notes"
fi

echo "Release publicada: ${TAG}"
gh release view "$TAG" --json url,assets --jq '{url, assets: [.assets[].name]}' || true
