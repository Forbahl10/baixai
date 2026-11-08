"""Acha no YouTube a mesma música de um serviço com DRM (Spotify, Apple Music) e baixa o áudio de lá.

O serviço de origem só fornece os metadados públicos (título, artista, duração). Aqui o Baixaí procura a música no
YouTube com o yt-dlp e escolhe o melhor resultado por título, artista e duração. Se nenhum resultado for confiável,
falha em vez de baixar a música errada.
"""
from __future__ import annotations

import json
import re
import subprocess
import unicodedata
from pathlib import Path

from ..errors import BaixaiError
from ..friendly import classify
from . import ytdlp
from .base import JobSpec, Result, RunContext, run_capture

SEARCH_RESULTS = 8
MIN_SCORE = 5      # abaixo disso não baixa nada
STRONG_SCORE = 9   # abaixo disso baixa, mas avisa que a correspondência é incerta
_BAD_WORDS = ("live", "ao vivo", "en vivo", "cover", "remix", "karaoke", "instrumental", "sped up", "slowed", "reverb",
              "nightcore", "8d", "acapella", "a cappella", "reaction", "tutorial", "mashup", "drumless", "extended", "edit",
              "acoustic", "bass boosted", "lofi", "lo fi", "1 hour", "10 hours")


# ------------------------------------------------------------------ nome da faixa (funções puras)
def primary_artist(track: dict) -> str:
    """Primeiro artista exato quando a lista existe ('Tyler, The Creator' não é cortado na vírgula)."""
    names = track.get("artists") or []
    return names[0] if names else str(track.get("artist") or "").split(",")[0].strip()


def label(track: dict) -> str:
    """'Artista - Música'; convidados que já aparecem no título (feat.) não se repetem."""
    names = track.get("artists") or []
    if names:
        title_n = _norm(track["title"])
        shown = [names[0], *[a for a in names[1:] if not _has_phrase(title_n, a)]]
        artist = ", ".join(shown)
    else:
        artist = str(track.get("artist") or "")
    return f"{artist} - {track['title']}" if artist else track["title"]


# ------------------------------------------------------------------ correspondência no YouTube (funções puras)
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s).split())


def _core_title(title: str) -> str:
    """'Nome (feat. X) - Remastered 2011' -> 'Nome'."""
    return re.sub(r"\s*[\(\[].*?[\)\]]", "", title).split(" - ")[0].strip() or title


_VERSION_WORDS = re.compile(r"\b(remix|mix|edit|extended|rework|dub|vip|bootleg|flip)\b", re.I)


def _version_tag(title: str) -> str:
    """'Bugatti (CID Extended Remix)' -> 'CID Extended Remix': remix e mix são outra gravação e entram na busca."""
    parts = re.findall(r"[\(\[]([^\)\]]+)[\)\]]", title) + title.split(" - ")[1:]
    return " ".join(p.strip() for p in parts if _VERSION_WORDS.search(p))


def _has_phrase(text_norm: str, phrase: str) -> bool:
    return f" {_norm(phrase)} " in f" {text_norm} "


def score(track: dict, cand: dict) -> int:
    title_n = _norm(cand.get("title") or "")
    channel = str(cand.get("channel") or cand.get("uploader") or "")
    want_title = _norm(_core_title(track["title"]))
    full_title_n = _norm(track["title"])
    want_artist = _norm(primary_artist(track))
    channel_names = [n for n in (track.get("match_artists") or [want_artist]) if _norm(n)]  # nomes aceitos para o canal
    s = 0
    if want_title and set(want_title.split()) <= set(title_n.split()):
        s += 3
    if any(_has_phrase(_norm(channel), n) for n in channel_names):  # canal do próprio artista vale mais que um reupload
        s += 3
    elif want_artist and _has_phrase(title_n, want_artist):
        s += 1
    if channel.endswith(" - Topic"):  # áudio oficial gerado pelo YouTube Music
        s += 3
    d, want_d = cand.get("duration"), track.get("duration")
    if isinstance(d, (int, float)) and want_d:
        diff = abs(d - want_d)
        s += 4 if diff <= 3 else 2 if diff <= 10 else 0 if diff <= 30 else -6
    for bad in _BAD_WORDS:
        if _has_phrase(title_n, bad) and not _has_phrase(full_title_n, bad):
            s -= 4
    return s


def pick_best(track: dict, candidates: list[dict]) -> tuple[dict, int]:
    ranked = sorted(((score(track, c), i, c) for i, c in enumerate(candidates) if c.get("id") or c.get("url")), key=lambda x: (-x[0], x[1]))
    if not ranked or ranked[0][0] < MIN_SCORE:
        raise BaixaiError("no_match", f"Não encontrei \"{label(track)}\" no YouTube com segurança (título, artista e duração não bateram). Nada foi baixado.")
    return ranked[0][2], ranked[0][0]


def search_query(track: dict) -> str:
    q = " ".join(x for x in (primary_artist(track), _core_title(track["title"]), _version_tag(track["title"])) if x)
    return re.sub(r"[\x00-\x1f\x7f]", " ", q)[:200]


def find_on_youtube(track: dict, settings: dict, runner=run_capture) -> tuple[dict, int]:
    args = [*ytdlp._cmd(settings), *ytdlp.common_args(settings, playlist=True), "-J", "--flat-playlist",
            "--", f"ytsearch{SEARCH_RESULTS}:{search_query(track)}"]  # depois de "--": o texto vindo de fora nunca vira opção
    try:
        rc, out, err = runner(args, timeout=120)
    except subprocess.TimeoutExpired:
        raise BaixaiError("timeout", "A busca no YouTube demorou demais. Tente novamente.", retryable=True) from None
    if rc != 0 or not out.strip():
        raise classify(err, "ytdlp")
    try:
        entries = [e for e in (json.loads(out).get("entries") or []) if isinstance(e, dict)]
    except (json.JSONDecodeError, AttributeError):
        raise BaixaiError("engine_error", "Resposta inesperada do yt-dlp na busca.") from None
    best, sc = pick_best(track, entries)
    vid = best.get("id")
    url = f"https://www.youtube.com/watch?v={vid}" if vid else best["url"]
    return {"url": url, "title": best.get("title") or "", "channel": best.get("channel") or best.get("uploader") or "", "duration": best.get("duration")}, sc


# ------------------------------------------------------------------ partes comuns dos adaptadores
def audio_info() -> dict:
    return {"source_codec": None, "source_abr": None, "mp3_bitrates": ytdlp.MP3_BITRATES, "can_embed_cover": True,
            "note": "O áudio vem do YouTube (geralmente 128 a 160 kbps). Uma taxa de bits maior no MP3 não melhora a qualidade."}


def download_track(source: str, track: dict, spec: JobSpec, outdir: Path, ctx: RunContext, finder=None) -> Result:
    """Procura `track` no YouTube e baixa o MP3 com o nome 'Artista - Música' que veio de `source`."""
    ctx.progress(None, "downloading", "procurando no YouTube")
    match, sc = (finder or find_on_youtube)(track, ctx.settings)
    ctx.check()
    ctx.log(f"{source}: {label(track)} -> {match['url']} (pontos {sc})")
    inner = JobSpec(spec.id, match["url"], "youtube", "ytdlp", "audio", spec.options, {**spec.meta, "filename": label(track)})
    res = ytdlp.download(inner, outdir, ctx)
    res.notes = [f"Áudio do YouTube: \"{match['title']}\" ({match['channel']}). Confira se é a versão certa.", *res.notes]
    if sc < STRONG_SCORE:
        res.notes.append("Correspondência incerta: o título, o artista ou a duração não bateram totalmente.")
    res.title, res.author = label(track), track["artist"]
    return res
