"""Spotify: lê só os metadados públicos (título, artista, duração) e baixa a mesma música do YouTube.

O áudio do Spotify é protegido por DRM e NUNCA é baixado nem decifrado aqui. Para cada faixa, o Baixaí lê a página
pública de incorporação (open.spotify.com/embed/...) e entrega a busca no YouTube para o ytmatch.py.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .. import platforms
from ..errors import BaixaiError
from ..urlsafe import safe_open
from . import ytmatch
from .base import JobSpec, Result, RunContext
from .ytmatch import (MIN_SCORE, SEARCH_RESULTS, STRONG_SCORE, _core_title, _has_phrase, _norm, find_on_youtube,  # noqa: F401
                      label, pick_best, primary_artist, score, search_query)

NAME = "spotify"
EMBED_URL = "https://open.spotify.com/embed/{type}/{id}"
MAX_PAGE_BYTES = 3_000_000
MAX_TRACKS = 500
DRM_NOTE = ("O Spotify protege o áudio com DRM, então o Baixaí não baixa do Spotify: ele procura a mesma música no YouTube "
            "e baixa o áudio de lá. Pode vir outra versão (ao vivo, clipe, remasterizada); confira o resultado.")


# ------------------------------------------------------------------ metadados públicos (funções puras)
def parse_embed(html: str) -> dict:
    """Extrai a entidade (faixa, álbum ou playlist) do JSON embutido na página pública de incorporação."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    try:
        entity = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"] if m else None
    except (ValueError, KeyError, TypeError):
        entity = None
    if not isinstance(entity, dict):
        raise BaixaiError("spotify_unreadable", "Não consegui ler as informações públicas deste link do Spotify (a página pode ter mudado ou o conteúdo não é público).")
    return entity


def _artist_names(e: dict) -> list[str]:
    names = [str(a["name"]).strip() for a in (e.get("artists") or []) if isinstance(a, dict) and a.get("name")]
    return names or ([str(e["subtitle"]).strip()] if e.get("subtitle") else [])


def track_from_entity(e: dict) -> dict:
    title = str(e.get("title") or e.get("name") or "").strip()
    if not title:
        raise BaixaiError("spotify_unreadable", "O Spotify não informou o nome desta música.")
    dur = e.get("duration")
    names = _artist_names(e)
    return {"id": e.get("id"), "title": title, "artist": ", ".join(names), "artists": names,
            "duration": (dur / 1000) if isinstance(dur, (int, float)) and dur > 0 else None}


def tracks_from_list(e: dict) -> list[dict]:
    out = []
    for t in e.get("trackList") or []:
        uri = str(t.get("uri") or "")
        if not uri.startswith("spotify:track:") or not t.get("title"):
            continue  # episódios de podcast e itens sem nome ficam de fora
        dur = t.get("duration")
        out.append({"id": uri.rsplit(":", 1)[-1], "title": str(t["title"]).strip(), "artist": str(t.get("subtitle") or "").strip(),
                    "duration": (dur / 1000) if isinstance(dur, (int, float)) and dur > 0 else None})
    return out


def fetch_entity(kind: str, item_id: str) -> dict:
    resp = safe_open(EMBED_URL.format(type=kind, id=item_id), timeout=30)
    try:
        if resp.status == 429:
            raise BaixaiError("rate_limited", "O Spotify limitou as consultas por agora. Tente de novo em alguns minutos.", retryable=True)
        if resp.status != 200:
            raise BaixaiError("unavailable", f"O Spotify não mostrou este conteúdo (HTTP {resp.status}): pode ser privado, removido ou indisponível na sua região.")
        body, total = [], 0
        while total < MAX_PAGE_BYTES:
            chunk = resp.read(65536)
            if not chunk:
                break
            body.append(chunk)
            total += len(chunk)
    finally:
        resp.close()
    return parse_embed(b"".join(body).decode("utf-8", "replace"))


# ------------------------------------------------------------------ interface do adaptador
def analyze(url: str, detected: platforms.Detected, settings: dict) -> dict:
    kind, item_id = detected.extra["type"], detected.extra["id"]
    e = fetch_entity(kind, item_id)
    base = {"engine": NAME, "thumbnail": None, "modes": ["audio"], "warnings": [DRM_NOTE], "audio": ytmatch.audio_info()}
    if kind == "track":
        t = track_from_entity(e)
        return {**base, "kind": "track", "title": label(t), "author": t["artist"], "duration": t["duration"]}
    tracks = tracks_from_list(e)
    if not tracks:
        raise BaixaiError("empty", "A página pública desta lista do Spotify não mostrou nenhuma música.")
    if len(tracks) >= 100:
        base["warnings"].append(f"A página pública do Spotify mostrou {len(tracks)} músicas; listas maiores podem vir incompletas.")
    tracks = tracks[:MAX_TRACKS]
    entries = [{"index": i, "url": f"https://open.spotify.com/track/{t['id']}", "title": label(t), "duration": t["duration"]} for i, t in enumerate(tracks, 1)]
    return {**base, "kind": "playlist", "title": e.get("title") or e.get("name"), "author": e.get("subtitle"),
            "entry_count": len(entries), "entries": entries, "truncated": False}


def download(spec: JobSpec, outdir: Path, ctx: RunContext) -> Result:
    det = platforms.detect(spec.url)
    if det is None or det.platform != NAME or det.kind != "track":
        raise BaixaiError("invalid_option", "Para baixar, use o link de uma música do Spotify (álbuns e playlists viram uma tarefa por música).")
    ctx.progress(None, "downloading", "lendo o Spotify")
    track = track_from_entity(fetch_entity("track", det.extra["id"]))
    ctx.check()
    return ytmatch.download_track(NAME, track, spec, outdir, ctx, finder=find_on_youtube)
