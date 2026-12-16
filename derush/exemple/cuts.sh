#!/usr/bin/env bash
# Prémontage généré par derush.py (6 coupes). Ré-encode en H.264/AAC.
set -euo pipefail
cd "$(dirname "$0")"
# 01 00:00:00.000 → 00:00:06.250  Intro + annonce
# 02 00:00:07.250 → 00:00:09.550  Annonce (suite)
# 03 00:00:19.200 → 00:00:22.350  Étape 1 (bonne prise)
# 04 00:00:22.950 → 00:00:27.000  Repérage
# 05 00:00:32.760 → 00:00:42.800  Partie 2 – choix des plans
# 06 00:00:43.880 → 00:00:54.400  Partie 3 + conclusion

ffmpeg -y -i test_formation.mp4 -filter_complex_script cuts.filter.txt \
  -map '[outv]' -map '[outa]' -c:a aac -b:a 192k -c:v libx264 -crf 18 -preset medium -movflags +faststart cuts_premontage.mp4
echo "OK : cuts_premontage.mp4"
