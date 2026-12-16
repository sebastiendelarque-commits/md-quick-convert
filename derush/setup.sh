#!/usr/bin/env bash
# Installe derush en local : vérifie ffmpeg, crée un venv isolé, installe les dépendances.
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  if command -v brew >/dev/null; then
    echo "ffmpeg absent : installation via Homebrew…"; brew install ffmpeg
  else
    echo "ffmpeg introuvable. Installez-le (Mac : brew install ffmpeg) puis relancez." >&2; exit 1
  fi
fi
PY=${PYTHON:-python3}
"$PY" -c 'import sys; assert sys.version_info >= (3, 9), "Python 3.9+ requis"'
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
# Lanceur : ./derush analyze video.mp4
cat > derush <<'SH'
#!/usr/bin/env bash
DIR="$(cd "$(dirname "$(readlink -f "$0" 2>/dev/null || echo "$0")")" && pwd)"
exec "$DIR/.venv/bin/python" "$DIR/derush.py" "$@"
SH
chmod +x derush derush.py
echo "OK. Essai : ./derush analyze ma_video.mp4"
echo "(Le premier lancement télécharge le modèle Whisper choisi, ~500 Mo pour small ; ensuite tout est hors ligne.)"
