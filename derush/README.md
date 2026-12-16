# derush : dérush vidéo local pour Claude

Équivalent local et open source du `video_read` « mode client » de GPT-6.3 Astra.

Le principe : au lieu d'envoyer la vidéo à un modèle, on calcule d'abord en local ce qui coûte peu, c'est-à-dire la transcription, les plans et les silences. Claude demande ensuite des **extraits ciblés** : images horodatées, recadrage, clip WAV avec ses mesures. Il produit enfin une **liste de coupes** exportable vers un logiciel de montage.

Tout tourne sur la machine. Seul le modèle Whisper est téléchargé une fois, depuis Hugging Face.

## Installation (Mac)

```bash
cd derush
./setup.sh          # vérifie/installe ffmpeg (brew), crée .venv, installe les dépendances
./derush --help
```

Pour en faire un skill Claude Code :

```bash
cp -R derush ~/.claude/skills/derush && ~/.claude/skills/derush/setup.sh
```

Si vos skills vivent dans un dossier `CLAUDE/`, copiez-le là, puis adaptez la variable `DERUSH` en tête de `SKILL.md`.

## Commandes

| Commande | Rôle | Sorties |
|---|---|---|
| `analyze VIDEO -o DIR` | tout ce qui est bon marché, en une passe | `probe.json`, `transcript.{txt,json,srt}`, `scenes.json`, `audio.json`, `contact_XX.jpg`, `candidates.json`, `summary.md` |
| `extract VIDEO --start S --end E [--fps 2] [--crop x,y,w,h] [--size WxH] [--audio] [--transcribe]` | équivalent de `video_read` | `extract_…/t_SSSSS.mmm.jpg`, `planche.jpg`, `audio.wav`, `manifest.json` (mots, silences, RMS, crête) |
| `export cuts.json [--formats edl,ffmpeg,fcpxml] [--pad 0.1]` | export des coupes | `cuts.edl` (CMX3600), `cuts.sh` + `cuts.filter.txt` (prémontage ffmpeg), `cuts.fcpxml` |
| `probe` / `transcribe` / `scenes` / `audio` / `contact` | étapes isolées | idem |

Outils utilisés : ffprobe (métadonnées), faster-whisper (transcription au mot près, langue détectée), PySceneDetect (plans), ffmpeg `silencedetect` + `ebur128` + `astats` (silences, loudness intégrée, RMS par seconde), Pillow (planches).

Les images de planche et d'extrait sont choisies avec `select` + `showinfo`. Chaque légende est donc l'horodatage **réel** de l'image, vérifié contre un timecode incrusté.

### Format des coupes

Les coupes listent les segments **gardés**, dans l'ordre du montage :

```json
{"video": "interview.mp4", "titre": "Interview – prémontage",
 "coupes": [{"in": 12.4, "out": 47.85, "label": "Présentation", "raison": "1re prise propre"}]}
```

## Méthode de travail pour Claude

Voir `SKILL.md`. En bref : `analyze`, puis lecture de la transcription et des candidats, puis `extract` uniquement sur les passages douteux, avec zoom temporel (`--fps 10-25`) ou spatial (`--crop`) si besoin. Ensuite `cuts.json`, `export`, et enfin retranscription du prémontage pour contrôle.

## Limites

- Claude n'entend pas l'audio. Il lit la transcription et les mesures (silences, LUFS, RMS). `--transcribe` sur un extrait aide pour les mots, mais pas pour le ton.
- Il perçoit mal les mouvements fins entre images échantillonnées.
- L'outil est adapté aux interviews, formations et vlogs. Il l'est moins au sport, à l'action et à la synchro musicale.
- Sur CPU, le modèle `small` traite environ 3 à 5 fois plus vite que le temps réel. `turbo` (large-v3-turbo) est plus précis en français, mais plus lent.
- L'EDL est en non-drop frame. Pour du 29,97 ou du 59,94 i/s, préférez le FCPXML, qui est exact à l'image.
