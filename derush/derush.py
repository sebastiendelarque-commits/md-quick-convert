#!/usr/bin/env python3
"""derush.py — dérush local d'une vidéo pour Claude (équivalent local de `video_read`).

Tout tourne en local (ffmpeg, faster-whisper, PySceneDetect). Rien n'est envoyé
à un service externe ; seul le modèle Whisper est téléchargé une fois (Hugging Face).

Sous-commandes :
  analyze  VIDEO -o DOSSIER   analyse « bon marché » complète (métadonnées, transcription,
                               plans, silences/niveau, planche contact, candidats, résumé)
  extract  VIDEO --start --end [--fps] [--crop x,y,w,h] [--size WxH] [--audio]
                               regarde un passage : images horodatées + planche + WAV
  export   CUTS.json           EDL CMX3600, script ffmpeg de prémontage, FCPXML (option)
  probe | transcribe | scenes | audio | contact   étapes isolées d'analyze
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

# --------------------------------------------------------------------------- utils


def die(msg: str) -> None:
    print(f"erreur : {msg}", file=sys.stderr)
    sys.exit(1)


def need_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            die(f"{tool} introuvable. Sur Mac : brew install ffmpeg")


def run(cmd: list[str], capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=capture, text=True, check=False)


def fmt_tc(t: float, ms: bool = True) -> str:
    """Secondes -> HH:MM:SS(.mmm)."""
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}" if ms else f"{h:02d}:{m:02d}:{int(s):02d}"


def parse_time(v: str) -> float:
    """Accepte 749, 749.5, 12:29, 00:12:29.5."""
    parts = str(v).split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise argparse.ArgumentTypeError(f"temps invalide : {v}")
    t = 0.0
    for n in nums:
        t = t * 60 + n
    return t


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- 1. métadonnées


def probe(video: Path) -> dict:
    p = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(video)])
    if p.returncode != 0:
        die(f"ffprobe a échoué : {p.stderr.strip()}")
    info = json.loads(p.stdout)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    a = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    fps_frac = Fraction(v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1") if v else Fraction(0)
    if fps_frac == 0 and v:
        fps_frac = Fraction(v.get("r_frame_rate", "25/1"))
    duration = float(info["format"].get("duration") or (v or {}).get("duration") or 0)
    rot = 0
    if v:
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = int(sd["rotation"])
        rot = int(v.get("tags", {}).get("rotate", rot))
    w, h = (v["width"], v["height"]) if v else (0, 0)
    if abs(rot) in (90, 270):
        w, h = h, w
    return {
        "fichier": str(video.resolve()),
        "duree_s": round(duration, 3),
        "duree_tc": fmt_tc(duration),
        "largeur": w,
        "hauteur": h,
        "rotation": rot,
        "fps": round(float(fps_frac), 3) if v else None,
        "fps_fraction": f"{fps_frac.numerator}/{fps_frac.denominator}" if v else None,
        "codec_video": v.get("codec_name") if v else None,
        "son": a is not None,
        "codec_audio": a.get("codec_name") if a else None,
        "canaux_audio": a.get("channels") if a else None,
        "frequence_audio": int(a["sample_rate"]) if a and a.get("sample_rate") else None,
        "taille_octets": int(info["format"].get("size", 0)),
        "start_time": float(info["format"].get("start_time") or 0.0),
    }


# --------------------------------------------------------------------------- 2. transcription


def transcribe(video: Path, out: Path, model_name: str, language: str | None, device: str, compute: str) -> dict:
    from faster_whisper import WhisperModel  # import tardif : lourd

    print(f"[transcription] modèle {model_name} ({device}/{compute})…", file=sys.stderr)
    model = WhisperModel(model_name, device=device, compute_type=compute)
    # Décodage par ffmpeg (16 kHz mono float32) : évite les soucis de version de PyAV
    import numpy as np

    raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(video), "-vn", "-ac", "1",
                          "-ar", "16000", "-f", "f32le", "-"], capture_output=True, check=True).stdout
    audio = np.frombuffer(raw, dtype=np.float32)
    segments, info = model.transcribe(
        audio,
        language=language,
        word_timestamps=True,
        vad_filter=False,  # on garde les hésitations et reprises : utiles au dérush
        condition_on_previous_text=False,
        initial_prompt="Euh, bon, alors, hum, voilà.",  # incite Whisper à garder les « euh »
    )
    segs = []
    for s in segments:
        words = [
            {"debut": round(w.start, 3), "fin": round(w.end, 3), "mot": w.word.strip(), "proba": round(w.probability, 3)}
            for w in (s.words or [])
        ]
        segs.append({"id": s.id, "debut": round(s.start, 3), "fin": round(s.end, 3), "texte": s.text.strip(), "mots": words})
        print(f"  {fmt_tc(s.start)} {s.text.strip()[:90]}", file=sys.stderr)
    data = {
        "langue": info.language,
        "proba_langue": round(info.language_probability, 3),
        "modele": model_name,
        "segments": segs,
    }
    write_json(out / "transcript.json", data)
    # Version texte compacte (ce que Claude lit en premier)
    lines = [f"[{fmt_tc(s['debut'])} → {fmt_tc(s['fin'])}] {s['texte']}" for s in segs]
    (out / "transcript.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    # SRT
    def srt_tc(t):
        return fmt_tc(t).replace(".", ",")
    srt = [f"{i}\n{srt_tc(s['debut'])} --> {srt_tc(s['fin'])}\n{s['texte']}\n" for i, s in enumerate(segs, 1)]
    (out / "transcript.srt").write_text("\n".join(srt), encoding="utf-8")
    return data


# --------------------------------------------------------------------------- 3. plans


def scenes(video: Path, out: Path, threshold: float, min_scene_s: float, fps: float | None) -> list[dict]:
    from scenedetect import ContentDetector, detect

    min_len = max(1, int(round(min_scene_s * (fps or 25))))
    print(f"[plans] PySceneDetect (seuil {threshold})…", file=sys.stderr)
    scene_list = detect(str(video), ContentDetector(threshold=threshold, min_scene_len=min_len), show_progress=False)
    def _sec(tc):
        return tc.seconds if isinstance(getattr(type(tc), "seconds", None), property) else tc.get_seconds()

    res = [
        {"plan": i, "debut": round(_sec(a), 3), "fin": round(_sec(b), 3), "duree": round(_sec(b) - _sec(a), 3)}
        for i, (a, b) in enumerate(scene_list, 1)
    ]
    write_json(out / "scenes.json", res)
    return res


# --------------------------------------------------------------------------- 4. silences & niveau

_SIL_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SIL_END = re.compile(r"silence_end:\s*(-?[\d.]+)\s*\|\s*silence_duration:\s*([\d.]+)")
_EBU_I = re.compile(r"I:\s*(-?[\d.]+|-inf)\s*LUFS")
_EBU_LRA = re.compile(r"LRA:\s*(-?[\d.]+)\s*LU")
_EBU_PEAK = re.compile(r"Peak:\s*(-?[\d.]+|-inf)\s*dBFS")


def audio_analysis(video: Path, out: Path, noise_db: float, min_sil: float, duration: float, window: float = 1.0) -> dict:
    print("[audio] silencedetect + ebur128 + niveau par seconde…", file=sys.stderr)
    rms_file = out / ".rms.txt"
    sr = 16000
    nsamp = int(sr * window)
    filt = (
        f"aresample={sr},pan=mono|c0=0.5*c0+0.5*c1,"
        f"silencedetect=noise={noise_db}dB:d={min_sil},"
        f"ebur128=peak=true,"
        f"asetnsamples=n={nsamp}:p=0,astats=metadata=1:reset=1:measure_overall=RMS_level:measure_perchannel=none,"
        f"ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file={rms_file}"
    )
    # pan suppose 2 canaux ; en mono on simplifie
    p = run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels", "-of", "csv=p=0", str(video)])
    if p.stdout.strip() == "1":
        filt = filt.replace("pan=mono|c0=0.5*c0+0.5*c1,", "")
    p = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(video), "-vn", "-af", filt, "-f", "null", "-"])
    err = p.stderr
    silences, cur = [], None
    for line in err.splitlines():
        if m := _SIL_START.search(line):
            cur = max(0.0, float(m.group(1)))
        elif (m := _SIL_END.search(line)) and cur is not None:
            silences.append({"debut": round(cur, 3), "fin": round(float(m.group(1)), 3), "duree": round(float(m.group(2)), 3)})
            cur = None
    if cur is not None:  # silence jusqu'à la fin
        silences.append({"debut": round(cur, 3), "fin": round(duration, 3), "duree": round(duration - cur, 3)})
    summary = err[err.rfind("Summary:"):] if "Summary:" in err else ""
    def grab(rx):
        m = rx.search(summary)
        return None if not m or m.group(1) == "-inf" else float(m.group(1))
    levels = []
    if rms_file.exists():
        t = None
        for line in rms_file.read_text().splitlines():
            if line.startswith("frame:"):
                m = re.search(r"pts_time:([\d.]+)", line)
                t = float(m.group(1)) if m else None
            elif "RMS_level=" in line and t is not None:
                v = line.split("=", 1)[1]
                levels.append({"t": round(t, 2), "rms_db": None if "inf" in v else round(float(v), 1)})
        rms_file.unlink()
    data = {
        "seuil_silence_db": noise_db,
        "duree_min_silence_s": min_sil,
        "loudness_integre_lufs": grab(_EBU_I),
        "plage_dynamique_lu": grab(_EBU_LRA),
        "crete_dbfs": grab(_EBU_PEAK),
        "silences": silences,
        "total_silence_s": round(sum(s["duree"] for s in silences), 2),
        "niveau_par_fenetre": {"fenetre_s": window, "valeurs": levels},
    }
    write_json(out / "audio.json", data)
    return data


# --------------------------------------------------------------------------- 5. planche contact


def _font(size: int):
    from PIL import ImageFont

    for cand in (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Helvetica.ttc",
        "/Library/Fonts/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if os.path.exists(cand):
            try:
                return ImageFont.truetype(cand, size)
            except OSError:
                pass
    return ImageFont.load_default()


def make_grid(images: list[tuple[float, Path]], dest: Path, cols: int, title: str = "", quality: int = 82) -> Path:
    """Assemble des images en grille, chaque vignette légendée par son temps."""
    from PIL import Image, ImageDraw

    if not images:
        return dest
    first = Image.open(images[0][1])
    tw, th = first.size
    rows = math.ceil(len(images) / cols)
    label_h = max(18, th // 9)
    head = 34 if title else 0
    sheet = Image.new("RGB", (cols * tw, head + rows * (th + label_h)), (20, 20, 20))
    draw = ImageDraw.Draw(sheet)
    font = _font(int(label_h * 0.75))
    if title:
        draw.text((8, 6), title, fill=(255, 255, 255), font=_font(20))
    for i, (t, path) in enumerate(images):
        im = Image.open(path).convert("RGB")
        if im.size != (tw, th):
            im = im.resize((tw, th))
        x, y = (i % cols) * tw, head + (i // cols) * (th + label_h)
        sheet.paste(im, (x, y))
        draw.rectangle([x, y + th, x + tw, y + th + label_h], fill=(0, 0, 0))
        draw.text((x + 4, y + th + 1), fmt_tc(t, ms=(t % 1 != 0)), fill=(255, 220, 0), font=font)
    sheet.save(dest, "JPEG", quality=quality)
    return dest


def grab_frames(video: Path, dest_pattern: Path, t0: float, t1: float, interval: float,
                vf_after: list[str], quality: list[str], src_start: float = 0.0) -> list[tuple[float, Path]]:
    """Extrait une image à t0, t0+interval, t0+2*interval… (< t1), en temps source.

    `select` prend la première image dont le temps >= cible ; `showinfo` donne son horodatage
    réel, qui sert de légende. Les légendes sont donc exactes, même à fréquence variable.
    """
    base = src_start + t0  # -copyts : t est le temps du conteneur (start_time inclus)
    sel = f"select='gte(t\\,{base:.4f}+{interval:.6f}*selected_n)*lt(t\\,{src_start + t1:.4f})',showinfo"
    vf = ",".join([sel] + vf_after)
    seek = max(0.0, t0 - 1.0)  # seek rapide un peu avant, puis précision via select
    # -t AVANT -i : durée lue côté entrée (côté sortie, -copyts la fausserait)
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-loglevel", "info", "-ss", f"{seek:.3f}", "-copyts",
           "-t", f"{t1 - seek + 0.5:.3f}", "-i", str(video), "-vf", vf, "-fps_mode", "vfr", *quality, str(dest_pattern)]
    p = run(cmd)
    if p.returncode != 0:
        die(f"ffmpeg : {p.stderr.strip()[-800:]}")
    times = [float(m.group(1)) - src_start for m in re.finditer(r"Parsed_showinfo.*?pts_time:\s*([\d.]+)", p.stderr)]
    files = sorted(dest_pattern.parent.glob(dest_pattern.name.replace("%05d", "*").replace("%04d", "*")))
    if len(files) != len(times):
        print(f"  avertissement : {len(files)} images pour {len(times)} horodatages", file=sys.stderr)
    return list(zip(times, files))


def contact_sheet(video: Path, out: Path, every: float, thumb_w: int, cols: int, per_sheet: int, duration: float,
                  src_start: float = 0.0) -> list[str]:
    print(f"[planche] une image toutes les {every}s…", file=sys.stderr)
    tmp = out / ".thumbs"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    # Une image au milieu de chaque intervalle de `every` secondes
    items = grab_frames(video, tmp / "%05d.jpg", every / 2, duration, every, [f"scale={thumb_w}:-2"], ["-q:v", "4"], src_start)
    sheets = []
    for k in range(0, len(items), per_sheet):
        chunk = items[k:k + per_sheet]
        name = out / f"contact_{k // per_sheet + 1:02d}.jpg"
        make_grid(chunk, name, cols, title=f"{video.name} — {fmt_tc(chunk[0][0], False)} → {fmt_tc(chunk[-1][0], False)} (1 image / {every:g}s)")
        sheets.append(name.name)
    shutil.rmtree(tmp, ignore_errors=True)
    return sheets


# --------------------------------------------------------------------------- candidats au dérush

FILLERS = {
    "fr": {"euh", "heu", "hum", "hmm", "bah", "ben", "bon", "voilà", "genre", "quoi", "enfin", "du coup"},
    "en": {"um", "uh", "erm", "hmm", "like", "so", "basically", "actually", "you know"},
}


def _norm(w: str) -> str:
    return re.sub(r"[^\w']", "", w.lower())


def candidates(transcript: dict | None, audio: dict | None, scenes_: list | None, duration: float,
               long_silence: float = 1.5, low_prob: float = 0.45) -> dict:
    """Signaux bon marché pour orienter le regard de Claude. Ce ne sont PAS des décisions."""
    cands = []
    if audio:
        for s in audio["silences"]:
            if s["duree"] >= long_silence:
                cands.append({"type": "silence_long", "debut": s["debut"], "fin": s["fin"],
                              "detail": f"{s['duree']:.1f}s de silence"})
    if transcript:
        lang = transcript.get("langue", "fr")
        fill = FILLERS.get(lang, FILLERS["en"]) | {"euh", "um", "uh", "hum"}
        words = [w for s in transcript["segments"] for w in s["mots"]]
        for w in words:
            if _norm(w["mot"]) in fill and _norm(w["mot"]) in {"euh", "heu", "hum", "hmm", "um", "uh", "erm"}:
                cands.append({"type": "hesitation", "debut": w["debut"], "fin": w["fin"], "detail": w["mot"]})
            elif (w["proba"] < low_prob and len(_norm(w["mot"])) > 2) or w["proba"] < 0.2:
                cands.append({"type": "mot_incertain", "debut": w["debut"], "fin": w["fin"],
                              "detail": f"{w['mot']} (p={w['proba']})"})
        # Reprises : un segment dont les 4 premiers mots répètent ceux d'un segment récent
        segs = transcript["segments"]
        for i, s in enumerate(segs):
            head = [_norm(m["mot"]) for m in s["mots"][:4]]
            if len(head) < 3:
                continue
            for j in range(max(0, i - 4), i):
                prev = [_norm(m["mot"]) for m in segs[j]["mots"]]
                for k in range(len(prev) - len(head) + 1):
                    if prev[k:k + len(head)] == head:
                        cands.append({"type": "reprise_probable", "debut": segs[j]["debut"], "fin": s["fin"],
                                      "detail": f"« {' '.join(head)} » répété (segments {segs[j]['id']} et {s['id']})"})
                        break
                else:
                    continue
                break
        # Répétitions de mot (« le le », « comment, euh, comment »)
        hes = {"euh", "heu", "hum", "hmm", "um", "uh", "erm"}
        for i, a in enumerate(words[:-1]):
            j = i + 1
            while j < len(words) and _norm(words[j]["mot"]) in hes:
                j += 1
            if j < len(words) and len(_norm(a["mot"])) > 1 and _norm(a["mot"]) == _norm(words[j]["mot"]):
                b = words[j]
                cands.append({"type": "begaiement", "debut": a["debut"], "fin": b["fin"],
                              "detail": " ".join(w["mot"] for w in words[i:j + 1])})
        # Débit : zones sans parole hors silences détectés (musique, bruit, etc.)
        if words:
            if words[0]["debut"] > 2:
                cands.append({"type": "debut_sans_parole", "debut": 0.0, "fin": words[0]["debut"], "detail": "avant le premier mot"})
            if duration - words[-1]["fin"] > 2:
                cands.append({"type": "fin_sans_parole", "debut": words[-1]["fin"], "fin": duration, "detail": "après le dernier mot"})
    # Zones sonores (hors silences) que Whisper n'a pas ou mal transcrites
    if audio and transcript is not None:
        words = [w for s in transcript["segments"] for w in s["mots"] if w["proba"] >= 0.2]
        edges = [0.0] + [x for s in audio["silences"] for x in (s["debut"], s["fin"])] + [duration]
        for a0, a1 in zip(edges[::2], edges[1::2]):
            if a1 - a0 < 0.6:
                continue
            covered = sum(max(0.0, min(w["fin"], a1) - max(w["debut"], a0)) for w in words)
            # les mots Whisper ont des trous entre eux : on tolère 50 % de couverture
            if covered < 0.35 * (a1 - a0):
                cands.append({"type": "son_non_transcrit", "debut": round(a0, 3), "fin": round(a1, 3),
                              "detail": f"{a1 - a0:.1f}s de son, {covered:.1f}s couverts par des mots fiables : "
                                        "musique, bruit, parole inaudible ou mal reconnue ?"})
    if audio and audio["niveau_par_fenetre"]["valeurs"]:
        vals = [v["rms_db"] for v in audio["niveau_par_fenetre"]["valeurs"] if v["rms_db"] is not None]
        if vals:
            med = sorted(vals)[len(vals) // 2]
            for v in audio["niveau_par_fenetre"]["valeurs"]:
                if v["rms_db"] is not None and v["rms_db"] > med + 12:
                    cands.append({"type": "pic_sonore", "debut": v["t"], "fin": v["t"] + audio["niveau_par_fenetre"]["fenetre_s"],
                                  "detail": f"{v['rms_db']} dB (médiane {med} dB) : rire, choc, saturation ?"})
    if scenes_:
        for s in scenes_:
            if s["duree"] < 0.6 and len(scenes_) > 1:
                cands.append({"type": "plan_tres_court", "debut": s["debut"], "fin": s["fin"], "detail": f"{s['duree']}s : flash, saut ?"})
    cands.sort(key=lambda c: c["debut"])
    counts: dict[str, int] = {}
    for c in cands:
        counts[c["type"]] = counts.get(c["type"], 0) + 1
    return {"note": "Indices automatiques à vérifier avec `extract`. Ce ne sont pas des décisions de coupe.",
            "compte": counts, "candidats": cands}


def write_summary(out: Path, meta: dict, transcript, scenes_, audio, cands, sheets) -> None:
    L = [f"# Dérush : {Path(meta['fichier']).name}", ""]
    L.append(f"- Durée : {meta['duree_tc']} ({meta['duree_s']} s), {meta['largeur']}x{meta['hauteur']} @ {meta['fps']} i/s, son : {'oui' if meta['son'] else 'non'}")
    if transcript:
        nw = sum(len(s["mots"]) for s in transcript["segments"])
        L.append(f"- Langue : {transcript['langue']} (p={transcript['proba_langue']}), {len(transcript['segments'])} segments, {nw} mots")
    if scenes_ is not None:
        L.append(f"- Plans : {len(scenes_)}")
    if audio:
        L.append(f"- Loudness intégrée : {audio['loudness_integre_lufs']} LUFS, LRA {audio['plage_dynamique_lu']} LU, crête {audio['crete_dbfs']} dBFS")
        L.append(f"- Silences (< {audio['seuil_silence_db']} dB, ≥ {audio['duree_min_silence_s']} s) : {len(audio['silences'])}, total {audio['total_silence_s']} s")
    if sheets:
        L.append(f"- Planches contact : {', '.join(sheets)}")
    if cands:
        L.append(f"- Candidats : {cands['compte']}")
    L += ["", "## Fichiers", "", "| Fichier | Contenu |", "|---|---|",
          "| `transcript.txt` | transcription par segment, horodatée (à lire en premier) |",
          "| `transcript.json` | idem, au mot près avec probabilités |",
          "| `scenes.json` | plans détectés |",
          "| `audio.json` | silences, loudness, niveau RMS par seconde |",
          "| `candidates.json` | passages suspects à vérifier |",
          "| `contact_XX.jpg` | planches contact horodatées |", ""]
    if scenes_:
        L += ["## Plans", ""] + [f"- #{s['plan']} {fmt_tc(s['debut'])} → {fmt_tc(s['fin'])} ({s['duree']:.1f}s)" for s in scenes_[:200]] + [""]
    if cands and cands["candidats"]:
        L += ["## Candidats (extrait)", ""]
        L += [f"- {fmt_tc(c['debut'])} → {fmt_tc(c['fin'])} · {c['type']} · {c['detail']}" for c in cands["candidats"][:150]]
        L.append("")
    (out / "summary.md").write_text("\n".join(L), encoding="utf-8")


# --------------------------------------------------------------------------- 6. extract (≈ video_read)


def extract(video: Path, out: Path, start: float, end: float, fps: float, crop: str | None, size: str | None,
            with_audio: bool, fmt: str, cols: int, analysis_dir: Path | None,
            retranscribe: str | None = None, language: str | None = None) -> dict:
    meta = probe(video)
    end = min(end, meta["duree_s"])
    if end <= start:
        die("--end doit être après --start")
    n_frames = math.ceil((end - start) * fps)
    if n_frames > 240:
        die(f"{n_frames} images demandées : réduisez la plage ou --fps (max 240 par extrait)")
    tag = f"{start:09.3f}-{end:09.3f}".replace(".", "_")
    dest = out / f"extract_{tag}_{fps:g}fps"
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    vf = []
    if crop:
        x, y, w, h = [int(v) for v in crop.split(",")]
        vf.append(f"crop={w}:{h}:{x}:{y}")
    if size:
        w, h = size.lower().split("x")
        vf.append(f"scale={w}:{h}:force_original_aspect_ratio=decrease")
    elif not crop:
        vf.append("scale='min(1280,iw)':-2")
    # Prise au milieu de chaque intervalle 1/fps (évite de tomber pile sur une transition)
    half = 0.5 / fps
    ext = "png" if fmt == "png" else "jpg"
    got = grab_frames(video, dest / f"tmp_%04d.{ext}", start + half, end, 1 / fps, vf,
                      ["-q:v", "3"] if ext == "jpg" else [], meta.get("start_time", 0.0))
    frames = []
    for t, f in got:
        name = dest / f"t_{t:09.3f}.{ext}"
        f.rename(name)
        frames.append({"t": round(t, 3), "tc": fmt_tc(t), "fichier": name.name})
    grid = make_grid([(fr["t"], dest / fr["fichier"]) for fr in frames], dest / "planche.jpg", cols,
                     title=f"{fmt_tc(start)} → {fmt_tc(end)} · {fps:g} i/s" + (f" · crop {crop}" if crop else ""))
    res = {"video": meta["fichier"], "debut": start, "fin": end, "fps": fps, "crop": crop, "taille": size,
           "dossier": str(dest), "planche": grid.name, "images": frames}
    if with_audio and meta["son"]:
        wav = dest / "audio.wav"
        p = run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", str(video),
                 "-t", f"{end - start:.3f}", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
        if p.returncode == 0:
            res["audio"] = wav.name
            # Mesures du clip : Claude n'entend pas, il lit ces chiffres
            q = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(wav), "-af",
                     "astats=measure_perchannel=none:measure_overall=RMS_level+Peak_level", "-f", "null", "-"])
            rms = re.search(r"RMS level dB:\s*(-?[\d.]+|-inf)", q.stderr)
            pk = re.search(r"Peak level dB:\s*(-?[\d.]+|-inf)", q.stderr)
            res["audio_rms_db"] = rms.group(1) if rms else None
            res["audio_crete_db"] = pk.group(1) if pk else None
    # Contexte texte : les mots prononcés dans la plage (si analyze a tourné)
    if analysis_dir and (analysis_dir / "transcript.json").exists():
        tr = load_json(analysis_dir / "transcript.json")
        words = [w for s in tr["segments"] for w in s["mots"] if w["fin"] > start and w["debut"] < end]
        res["mots"] = [f"{w['debut']:.2f} {w['mot']}" for w in words]
        res["texte"] = " ".join(w["mot"] for w in words)
    if analysis_dir and (analysis_dir / "audio.json").exists():
        au = load_json(analysis_dir / "audio.json")
        res["silences"] = [s for s in au["silences"] if s["fin"] > start and s["debut"] < end]
    if retranscribe and meta["son"]:
        # Retranscription du seul extrait : plus fiable sur un passage court et ambigu
        from faster_whisper import WhisperModel
        import numpy as np

        raw = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}",
                              "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                             capture_output=True, check=True).stdout
        model = WhisperModel(retranscribe, device="auto", compute_type="int8")
        segs, _ = model.transcribe(np.frombuffer(raw, dtype=np.float32), language=language, word_timestamps=True,
                                   condition_on_previous_text=False, initial_prompt="Euh, hum, bon, voilà.")
        res["retranscription"] = [f"{start + w.start:.2f} {w.word.strip()} (p={w.probability:.2f})"
                                  for sg in segs for w in (sg.words or [])]
    write_json(dest / "manifest.json", res)
    return res


# --------------------------------------------------------------------------- 7. export des coupes


def _tc_frames(t: float, fps_tb: int, fps_real: float) -> str:
    f = int(round(t * fps_real))
    ff = f % fps_tb
    s = f // fps_tb
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}:{ff:02d}"


def load_cuts(path: Path) -> dict:
    data = load_json(path)
    if isinstance(data, list):
        data = {"coupes": data}
    cuts = data.get("coupes") or data.get("cuts") or []
    for i, c in enumerate(cuts, 1):
        for k in ("in", "out"):
            if isinstance(c.get(k), str):
                c[k] = parse_time(c[k])
        if c["out"] <= c["in"]:
            die(f"coupe {i} : out ({c['out']}) <= in ({c['in']})")
        c.setdefault("label", f"Coupe {i}")
        c.setdefault("raison", "")
    data["coupes"] = cuts
    return data


def export_edl(cuts: list, video: Path, fps: float, dest: Path, title: str) -> None:
    tb = int(round(fps)) or 25
    L = [f"TITLE: {title}", "FCM: NON-DROP FRAME", ""]
    rec = 3600.0  # 01:00:00:00
    reel = re.sub(r"[^A-Za-z0-9]", "", video.stem)[:8].upper() or "AX"
    for i, c in enumerate(cuts, 1):
        dur = c["out"] - c["in"]
        L.append(f"{i:03d}  {reel:<8} AA/V  C        {_tc_frames(c['in'], tb, fps)} {_tc_frames(c['out'], tb, fps)} "
                 f"{_tc_frames(rec, tb, tb)} {_tc_frames(rec + dur, tb, tb)}")
        L.append(f"* FROM CLIP NAME: {video.name}")
        L.append(f"* LOC: {_tc_frames(rec, tb, tb)} YELLOW {c['label'][:60]}")
        if c.get("raison"):
            L.append(f"* COMMENT: {c['raison'][:200]}")
        L.append("")
        rec += round(dur * fps) / fps
    dest.write_text("\n".join(L), encoding="utf-8")


def export_ffmpeg(cuts: list, video: Path, dest: Path, has_audio: bool) -> None:
    parts, ins = [], []
    for i, c in enumerate(cuts):
        parts.append(f"[0:v]trim=start={c['in']:.3f}:end={c['out']:.3f},setpts=PTS-STARTPTS[v{i}];")
        ins.append(f"[v{i}]")
        if has_audio:
            parts.append(f"[0:a]atrim=start={c['in']:.3f}:end={c['out']:.3f},asetpts=PTS-STARTPTS,"
                         f"afade=t=in:d=0.01,afade=t=out:st={max(0, c['out'] - c['in'] - 0.01):.3f}:d=0.01[a{i}];")
            ins.append(f"[a{i}]")
    parts.append("".join(ins) + f"concat=n={len(cuts)}:v=1:a={1 if has_audio else 0}[outv]" + ("[outa]" if has_audio else ""))
    filt = dest.with_suffix(".filter.txt")
    filt.write_text("\n".join(parts), encoding="utf-8")
    maps = "-map '[outv]'" + (" -map '[outa]' -c:a aac -b:a 192k" if has_audio else "")
    out_mp4 = dest.with_name(dest.stem + "_premontage.mp4")
    script = f"""#!/usr/bin/env bash
# Prémontage généré par derush.py ({len(cuts)} coupes). Ré-encode en H.264/AAC.
set -euo pipefail
cd "$(dirname "$0")"
""" + "".join(f"# {i+1:02d} {fmt_tc(c['in'])} → {fmt_tc(c['out'])}  {c['label']}\n" for i, c in enumerate(cuts)) + f"""
ffmpeg -y -i {shlex.quote(str(video.resolve()))} -filter_complex_script {shlex.quote(filt.name)} \\
  {maps} -c:v libx264 -crf 18 -preset medium -movflags +faststart {shlex.quote(out_mp4.name)}
echo "OK : {out_mp4.name}"
"""
    dest.write_text(script, encoding="utf-8")
    dest.chmod(0o755)


def export_fcpxml(cuts: list, video: Path, meta: dict, dest: Path, title: str) -> None:
    from xml.sax.saxutils import escape, quoteattr

    fr = Fraction(meta["fps_fraction"] or "25/1")
    fd = Fraction(fr.denominator, fr.numerator)  # durée d'une image

    def rt(t: float) -> str:
        frames = round(t * fr)
        v = frames * fd
        return f"{v.numerator}/{v.denominator}s" if v.denominator != 1 else f"{v.numerator}s"

    total = sum(round((c["out"] - c["in"]) * fr) for c in cuts) * fd
    src = video.resolve().as_uri()
    clips, off = [], Fraction(0)
    for c in cuts:
        d = round((c["out"] - c["in"]) * fr) * fd
        clips.append(
            f'        <asset-clip ref="r2" name={quoteattr(c["label"])} offset="{rt(float(off))}" start="{rt(c["in"])}" '
            f'duration="{rt(float(d))}" tcFormat="NDF">\n'
            f'          <note>{escape(c.get("raison", ""))}</note>\n        </asset-clip>')
        off += d
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.9">
  <resources>
    <format id="r1" frameDuration="{fd.numerator}/{fd.denominator}s" width="{meta['largeur']}" height="{meta['hauteur']}"/>
    <asset id="r2" name={quoteattr(video.stem)} start="0s" duration="{rt(meta['duree_s'])}" hasVideo="1" hasAudio="{1 if meta['son'] else 0}" format="r1">
      <media-rep kind="original-media" src={quoteattr(src)}/>
    </asset>
  </resources>
  <library>
    <event name={quoteattr(title)}>
      <project name={quoteattr(title)}>
        <sequence format="r1" duration="{rt(float(total))}" tcStart="0s" tcFormat="NDF">
          <spine>
{chr(10).join(clips)}
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""
    dest.write_text(xml, encoding="utf-8")


# --------------------------------------------------------------------------- CLI


def cmd_analyze(a) -> None:
    need_ffmpeg()
    video = Path(a.video)
    out = Path(a.out or f"{video.stem}_derush")
    out.mkdir(parents=True, exist_ok=True)
    meta = probe(video)
    write_json(out / "probe.json", meta)
    print(f"[probe] {meta['duree_tc']} {meta['largeur']}x{meta['hauteur']} @ {meta['fps']} i/s, son={meta['son']}", file=sys.stderr)
    tr = au = sc = None
    sheets = []
    if meta["son"] and not a.no_transcript:
        tr = transcribe(video, out, a.model, a.language, a.device, a.compute_type)
    if not a.no_scenes:
        sc = scenes(video, out, a.scene_threshold, a.min_scene, meta["fps"])
    if meta["son"]:
        au = audio_analysis(video, out, a.silence_db, a.silence_min, meta["duree_s"])
    if not a.no_contact:
        sheets = contact_sheet(video, out, a.every, a.thumb_width, a.cols, a.per_sheet, meta["duree_s"], meta["start_time"])
    cands = candidates(tr, au, sc, meta["duree_s"])
    write_json(out / "candidates.json", cands)
    write_summary(out, meta, tr, sc, au, cands, sheets)
    print(f"\nTerminé → {out}/summary.md", file=sys.stderr)


def cmd_extract(a) -> None:
    need_ffmpeg()
    video = Path(a.video)
    out = Path(a.out or f"{video.stem}_derush")
    res = extract(video, out, a.start, a.end, a.fps, a.crop, a.size, a.audio, a.format, a.cols, out,
                  a.transcribe, a.language)
    print(json.dumps({k: v for k, v in res.items() if k != "images"} | {"nb_images": len(res["images"])}, ensure_ascii=False, indent=2))


def cmd_export(a) -> None:
    need_ffmpeg()
    cuts_path = Path(a.cuts)
    data = load_cuts(cuts_path)
    video = Path(a.video or data.get("video") or "")
    if not video.exists() and not video.is_absolute() and (cuts_path.parent / video).exists():
        video = cuts_path.parent / video
    if not video.exists():
        die("vidéo introuvable : passez --video ou renseignez \"video\" dans le JSON")
    meta = probe(video)
    cuts = data["coupes"]
    for c in cuts:
        if c["out"] > meta["duree_s"] + 0.05:
            die(f"« {c['label']} » : out {c['out']} > durée {meta['duree_s']}")
    if a.pad:
        for c in cuts:  # "pad": false sur une coupe calée à l'image près (changement de plan)
            if c.get("pad", True):
                c["in"], c["out"] = max(0.0, c["in"] - a.pad), min(meta["duree_s"], c["out"] + a.pad)
    out = Path(a.out or cuts_path.parent)
    out.mkdir(parents=True, exist_ok=True)
    title = data.get("titre") or f"{video.stem} prémontage"
    base = out / cuts_path.stem
    done = []
    if "edl" in a.formats:
        export_edl(cuts, video, meta["fps"], base.with_suffix(".edl"), title); done.append(base.with_suffix(".edl"))
    if "ffmpeg" in a.formats:
        export_ffmpeg(cuts, video, base.with_suffix(".sh"), meta["son"]); done.append(base.with_suffix(".sh"))
    if "fcpxml" in a.formats:
        export_fcpxml(cuts, video, meta, base.with_suffix(".fcpxml"), title); done.append(base.with_suffix(".fcpxml"))
    total = sum(c["out"] - c["in"] for c in cuts)
    print(f"{len(cuts)} coupes, {fmt_tc(total)} gardées sur {meta['duree_tc']} ({100 * total / meta['duree_s']:.0f} %)")
    for d in done:
        print(f"  → {d}")


def main() -> None:
    P = argparse.ArgumentParser(prog="derush", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    S = P.add_subparsers(dest="cmd", required=True)

    def common_out(p):
        p.add_argument("video")
        p.add_argument("-o", "--out", help="dossier de sortie (défaut : <nom>_derush)")

    p = S.add_parser("analyze", help="analyse complète bon marché"); common_out(p)
    p.add_argument("--model", default="small", help="modèle Whisper : tiny, base, small, medium, large-v3, turbo… (défaut small)")
    p.add_argument("--language", default=None, help="forcer la langue (fr, en…) ; défaut : détection")
    p.add_argument("--device", default="auto"); p.add_argument("--compute-type", default="int8")
    p.add_argument("--every", type=float, default=10, help="planche : une image toutes les N s (défaut 10)")
    p.add_argument("--thumb-width", type=int, default=320); p.add_argument("--cols", type=int, default=6)
    p.add_argument("--per-sheet", type=int, default=36, help="vignettes par planche (défaut 36)")
    p.add_argument("--scene-threshold", type=float, default=27.0); p.add_argument("--min-scene", type=float, default=0.5)
    p.add_argument("--silence-db", type=float, default=-35.0); p.add_argument("--silence-min", type=float, default=0.5)
    p.add_argument("--no-transcript", action="store_true"); p.add_argument("--no-scenes", action="store_true")
    p.add_argument("--no-contact", action="store_true")
    p.set_defaults(fn=cmd_analyze)

    p = S.add_parser("extract", help="regarder un passage (≈ video_read)"); common_out(p)
    p.add_argument("--start", type=parse_time, required=True); p.add_argument("--end", type=parse_time, required=True)
    p.add_argument("--fps", type=float, default=2.0)
    p.add_argument("--crop", help="x,y,w,h en pixels source"); p.add_argument("--size", help="WxH max, ex. 768x432")
    p.add_argument("--audio", action="store_true", help="exporter aussi le WAV + mesures")
    p.add_argument("--format", choices=["jpg", "png"], default="jpg"); p.add_argument("--cols", type=int, default=4)
    p.add_argument("--transcribe", nargs="?", const="small", metavar="MODELE",
                   help="retranscrire l'extrait seul (défaut small ; ex. medium, large-v3 pour plus de précision)")
    p.add_argument("--language", default=None)
    p.set_defaults(fn=cmd_extract)

    p = S.add_parser("export", help="exporter une liste de coupes"); p.add_argument("cuts", help="cuts.json")
    p.add_argument("--video"); p.add_argument("-o", "--out")
    p.add_argument("--formats", default="edl,ffmpeg,fcpxml", help="liste parmi edl,ffmpeg,fcpxml")
    p.add_argument("--pad", type=float, default=0.0, help="marge ajoutée avant/après chaque coupe (s)")
    p.set_defaults(fn=cmd_export)

    # Étapes isolées
    for name in ("probe", "transcribe", "scenes", "audio", "contact"):
        p = S.add_parser(name, help=f"étape seule : {name}"); common_out(p)
        p.add_argument("--model", default="small"); p.add_argument("--language", default=None)
        p.add_argument("--device", default="auto"); p.add_argument("--compute-type", default="int8")
        p.add_argument("--every", type=float, default=10); p.add_argument("--thumb-width", type=int, default=320)
        p.add_argument("--cols", type=int, default=6); p.add_argument("--per-sheet", type=int, default=36)
        p.add_argument("--scene-threshold", type=float, default=27.0); p.add_argument("--min-scene", type=float, default=0.5)
        p.add_argument("--silence-db", type=float, default=-35.0); p.add_argument("--silence-min", type=float, default=0.5)
        p.set_defaults(fn=lambda a, n=name: step(a, n))

    a = P.parse_args()
    a.fn(a)


def step(a, name: str) -> None:
    need_ffmpeg()
    video = Path(a.video)
    out = Path(a.out or f"{video.stem}_derush"); out.mkdir(parents=True, exist_ok=True)
    meta = probe(video)
    if name == "probe":
        write_json(out / "probe.json", meta); print(json.dumps(meta, ensure_ascii=False, indent=2))
    elif name == "transcribe":
        transcribe(video, out, a.model, a.language, a.device, a.compute_type)
    elif name == "scenes":
        print(json.dumps(scenes(video, out, a.scene_threshold, a.min_scene, meta["fps"]), indent=2))
    elif name == "audio":
        d = audio_analysis(video, out, a.silence_db, a.silence_min, meta["duree_s"])
        print(json.dumps({k: v for k, v in d.items() if k != "niveau_par_fenetre"}, ensure_ascii=False, indent=2))
    elif name == "contact":
        print(contact_sheet(video, out, a.every, a.thumb_width, a.cols, a.per_sheet, meta["duree_s"], meta["start_time"]))


if __name__ == "__main__":
    main()
