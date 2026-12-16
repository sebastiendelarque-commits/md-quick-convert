---
name: derush
description: Dérush local d'une vidéo (interview, formation, vlog) avant la découpe. Transcrit au mot près, détecte plans et silences, produit une planche contact, laisse Claude regarder seulement les passages utiles avec `extract`, puis exporte une liste de coupes (JSON, EDL CMX3600, script ffmpeg, FCPXML). À utiliser dès qu'il faut sélectionner, nettoyer ou pré-monter des rushes parlés. Tout reste en local.
---

# Dérush vidéo local

Ce skill reproduit en local le principe du `video_read` « mode client » de GPT-6.3 Astra. Claude ne reçoit jamais la vidéo entière. Il demande des **extraits ciblés** (plage, cadence, recadrage, taille), regarde les images, lit les mesures audio, puis décide. Le fichier original reste sur la machine.

Outil : `DERUSH=~/.claude/skills/derush/derush` (lanceur créé par `setup.sh`). Adaptez le chemin si le skill est ailleurs.

## Déroulé (du moins cher au plus cher)

1. **Analyse bon marché** (une seule fois par vidéo) :
   ```bash
   $DERUSH analyze "VIDEO.mp4" -o "VIDEO_derush" --every 10
   ```
   Options utiles : `--model turbo` (meilleur français, plus lent), `--language fr`, `--every 5` pour les vidéos courtes, `--silence-db -40` si le fond est très calme.

2. **Lire, sans regarder d'images** :
   - `summary.md` : vue d'ensemble, plans, candidats ;
   - `transcript.txt` : le contenu (la base des décisions éditoriales) ;
   - `candidates.json` : silences longs, « euh », bégaiements, reprises, mots incertains, son non transcrit, pics sonores, plans très courts.

   Les candidats sont des **indices**, pas des décisions.

3. **Survoler** une ou deux `contact_XX.jpg` pour situer les décors, les plans et les cartons.

4. **Regarder seulement les passages candidats** :
   ```bash
   $DERUSH extract "VIDEO.mp4" -o "VIDEO_derush" --start 749 --end 751 --fps 2 --size 768x432 --audio
   ```
   Puis lire `extract_…/planche.jpg` (grille horodatée) et `manifest.json` (mots prononcés, silences, niveau RMS et crête du clip).

   Si un doute persiste :
   - **zoom temporel** : plage plus courte et `--fps 10` à `25`, pour trouver l'image exacte d'un raccord ;
   - **zoom spatial** : `--crop x,y,w,h` en pixels source (regard, mains, écran, mise au point) ;
   - **doute sur ce qui est dit** : `--transcribe` (ou `--transcribe medium`) retranscrit l'extrait seul, ce qui est plus fiable que la passe globale sur un passage court.

   Budget : en général, moins de 10 extraits par tranche de 10 minutes de rush. Au-delà de 240 images, l'outil refuse.

5. **Écrire la liste de coupes** `VIDEO_derush/cuts.json`. Ce sont les segments **gardés**, dans l'ordre du montage :
   ```json
   {
     "video": "/chemin/absolu/VIDEO.mp4",
     "titre": "Interview X – prémontage",
     "coupes": [
       {"in": 12.40, "out": 47.85, "label": "Présentation", "raison": "1re prise propre ; la reprise de 47,9 à 61,0 s est écartée"}
     ]
   }
   ```
   `in` et `out` sont en secondes (ou en `HH:MM:SS.mmm`). Règles de raccord :
   - couper dans les silences, jamais au milieu d'un mot ;
   - laisser 0,1 à 0,2 s d'air avant la première syllabe ;
   - caler les `in` et `out` proches d'un changement de plan sur l'image exacte, vérifiée avec `extract --fps 25`, et ajouter `"pad": false` à ces coupes pour que `--pad` ne fasse pas déborder sur le plan voisin.

6. **Exporter** :
   ```bash
   $DERUSH export "VIDEO_derush/cuts.json"            # EDL + script ffmpeg + FCPXML
   $DERUSH export cuts.json --formats edl --pad 0.1   # marge de 0,1 s (sauf coupes "pad": false)
   bash VIDEO_derush/cuts.sh                          # rend le prémontage MP4
   ```
   - `cuts.edl` (CMX3600) : DaVinci Resolve, Premiere, Avid.
   - `cuts.fcpxml` : Final Cut Pro et Resolve.
   - `cuts.sh` : prémontage ffmpeg autonome.

7. **Contrôler** : `$DERUSH transcribe VIDEO_derush/cuts_premontage.mp4 -o check`, puis relire les raccords. Ouvrir `contact` sur le prémontage si besoin.

## Limites (à rappeler à l'utilisateur)

- Claude **n'entend pas** : il dispose seulement de la transcription, des silences, de la loudness et du RMS. Le ton, l'émotion, un souffle, une musique ou un bruit parasite lui échappent. Signalez les passages `son_non_transcrit` et `pic_sonore` pour une écoute humaine.
- Il **perçoit mal les mouvements fins** entre images échantillonnées (geste rapide, flou de bougé bref, synchro labiale).
- **Convient bien** aux interviews, formations, vlogs et podcasts filmés. **Convient moins** au sport, à l'action et à la synchro musicale ou au montage sur le rythme.
- Les horodatages des mots Whisper peuvent glisser de 0,1 à 0,5 s. Les silences ffmpeg sont plus fiables pour placer les coupes.
