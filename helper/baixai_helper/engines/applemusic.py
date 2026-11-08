"""Apple Music: lê só os metadados públicos (título, artista, duração) e baixa a mesma música do YouTube.

O áudio do Apple Music é protegido por DRM (FairPlay) e NUNCA é baixado nem decifrado aqui. Músicas e álbuns vêm da
API pública de busca do iTunes (itunes.apple.com/lookup); playlists vêm do JSON embutido na página pública
(music.apple.com/<loja>/playlist/...). A busca no YouTube fica no ytmatch.py.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import urlencode

from .. import platforms
from ..errors import BaixaiError
from ..urlsafe import safe_open
from . import ytmatch
from .base import JobSpec, Result, RunContext
from .ytmatch import find_on_youtube, label

NAME = "applemusic"
LOOKUP_URL = "https://itunes.apple.com/lookup?{query}"
PLAYLIST_URL = "https://music.apple.com/{sf}/playlist/{id}"
SONG_URL = "https://music.apple.com/{sf}/song/{id}"
DEFAULT_STOREFRONT = "us"
MAX_LOOKUP_BYTES = 2_000_000
MAX_PAGE_BYTES = 12_000_000
MAX_TRACKS = 500
RETRIES = 2  # a API do iTunes responde 403/429 com consultas demais seguidas, e às vezes a conexão cai
DRM_NOTE = ("O Apple Music protege o áudio com DRM, então o Baixaí não baixa do Apple Music: ele procura a mesma música no "
            "YouTube e baixa o áudio de lá. Pode vir outra versão (ao vivo, clipe, remasterizada); confira o resultado.")
_UNREADABLE = "Não consegui ler as informações públicas deste link do Apple Music (a página pode ter mudado ou o conteúdo não é público)."
_sleep = time.sleep


# ------------------------------------------------------------------ rede
def _fetch(url: str, max_bytes: int) -> bytes:
    status = 0
    for attempt in range(RETRIES + 1):
        try:
            resp = safe_open(url, timeout=30)
        except BaixaiError as e:  # conexão caiu no meio: tenta de novo antes de desistir
            if e.code != "network" or attempt == RETRIES:
                raise
            _sleep(2 * 3 ** attempt)
            continue
        try:
            status = resp.status
            if status == 200:
                body, total = [], 0
                while total < max_bytes:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    body.append(chunk)
                    total += len(chunk)
                return b"".join(body)
        finally:
            resp.close()
        if status in (403, 429, 503) and attempt < RETRIES:
            _sleep(2 * 3 ** attempt)  # 2 s, depois 6 s
            continue
        break
    if status in (403, 429):
        raise BaixaiError("rate_limited", "O Apple Music limitou as consultas por agora. Tente de novo em alguns minutos.", retryable=True)
    raise BaixaiError("unavailable", f"O Apple Music não mostrou este conteúdo (HTTP {status}): pode ser privado, removido ou indisponível na sua região.")


# ------------------------------------------------------------------ API pública do iTunes (funções puras)
def parse_lookup(text: str) -> list[dict]:
    try:
        results = json.loads(text)["results"]
    except (ValueError, KeyError, TypeError):
        results = None
    if not isinstance(results, list):
        raise BaixaiError("applemusic_unreadable", _UNREADABLE)
    return [r for r in results if isinstance(r, dict)]


def _seconds(ms) -> float | None:
    return ms / 1000 if isinstance(ms, (int, float)) and not isinstance(ms, bool) and ms > 0 else None


def _artist_fields(artist: str) -> dict:
    """A Apple junta os artistas num texto só ('KAROL G, Judeline & rusowsky'). O texto inteiro vai para o nome e a busca;
    o canal do YouTube também vale se for do primeiro artista da lista."""
    first = re.split(r",\s+|\s+&\s+", artist)[0].strip()
    return {"artist": artist, "artists": [artist] if artist else [], "match_artists": list(dict.fromkeys(n for n in (artist, first) if n))}


def track_from_result(r: dict) -> dict | None:
    """Uma música da API do iTunes. O artista fica inteiro ('Earth, Wind & Fire' não é cortado na vírgula)."""
    title, artist = str(r.get("trackName") or "").strip(), str(r.get("artistName") or "").strip()
    if r.get("kind") != "song" or not title or not r.get("trackId"):
        return None
    return {"id": str(r["trackId"]), "title": title, **_artist_fields(artist), "duration": _seconds(r.get("trackTimeMillis"))}


def album_from_results(results: list[dict]) -> dict:
    """Sem "total": o trackCount da Apple conta itens que não são músicas (encarte, clipe) e geraria aviso falso."""
    coll = next((r for r in results if r.get("wrapperType") == "collection"), {})
    songs = sorted((r for r in results if r.get("kind") == "song"), key=lambda r: (r.get("discNumber") or 0, r.get("trackNumber") or 0))
    tracks = [t for t in map(track_from_result, songs) if t]
    return {"title": coll.get("collectionName") or (songs[0].get("collectionName") if songs else None),
            "author": coll.get("artistName"), "total": None, "tracks": tracks}


def lookup(item_id: str, storefront: str, songs: bool = False) -> list[dict]:
    q = {"id": item_id, "country": storefront}
    if songs:
        q.update(entity="song", limit="200")
    raw = _fetch(LOOKUP_URL.format(query=urlencode(q)), MAX_LOOKUP_BYTES)
    return parse_lookup(raw.decode("utf-8", "replace"))


def fetch_song(item_id: str, storefront: str) -> dict:
    """Busca na loja do link; se a música não estiver lá, tenta a loja dos EUA (só os metadados importam)."""
    for sf in dict.fromkeys((storefront, DEFAULT_STOREFRONT)):
        for r in lookup(item_id, sf):
            t = track_from_result(r)
            if t:
                return t
    raise BaixaiError("unavailable", "O Apple Music não encontrou esta música (pode ter sido removida ou não estar disponível na sua região).")


def fetch_album(item_id: str, storefront: str) -> dict:
    """Mesma regra da música: sem nenhuma faixa na loja do link, tenta a dos EUA."""
    info: dict = {"title": None, "author": None, "total": None, "tracks": []}
    for sf in dict.fromkeys((storefront, DEFAULT_STOREFRONT)):
        info = album_from_results(lookup(item_id, sf, songs=True))
        if info["tracks"]:
            break
    return info


# ------------------------------------------------------------------ página pública da playlist (funções puras)
def _json_script(html: str, pattern: str):
    m = re.search(pattern, html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except ValueError:
        return None


def _iso_seconds(s) -> float | None:
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", str(s or ""))
    if not m or not any(m.groups()):
        return None
    h, mi, se = m.groups()
    return (int(h or 0) * 3600 + int(mi or 0) * 60 + float(se or 0)) or None


def _from_server_data(data) -> dict | None:
    """JSON 'serialized-server-data': seção 'trackLockup' com título, artista, duração e id de cada música."""
    sections = []
    for page in (data.get("data") if isinstance(data, dict) else None) or []:
        if isinstance(page, dict) and isinstance(page.get("data"), dict):
            sections += [s for s in page["data"].get("sections") or [] if isinstance(s, dict)]
    header = next((s["items"][0] for s in sections if s.get("itemKind") == "containerDetailHeaderLockup" and s.get("items")), {})
    tracks = []
    for s in sections:
        if s.get("itemKind") != "trackLockup":
            continue
        for it in s.get("items") or []:
            cd = it.get("contentDescriptor") if isinstance(it, dict) else None
            if not isinstance(cd, dict):
                continue
            sid = str((cd.get("identifiers") or {}).get("storeAdamID") or "")
            title, artist = str(it.get("title") or "").strip(), str(it.get("artistName") or "").strip()
            if cd.get("kind") != "song" or not sid.isdigit() or not title:
                continue  # clipes e itens sem nome ficam de fora
            tracks.append({"id": sid, "title": title, **_artist_fields(artist), "duration": _seconds(it.get("duration"))})
    if not tracks:
        return None
    links = header.get("subtitleLinks") or []
    author = links[0].get("title") if links and isinstance(links[0], dict) else None
    total = header.get("trackCount")
    return {"title": header.get("title"), "author": author, "total": total if isinstance(total, int) else None, "tracks": tracks}


def _from_json_ld(ld) -> dict | None:
    """Plano B: dados schema.org da página (sem artista; o download busca o artista pela API)."""
    if not isinstance(ld, dict):
        return None
    tracks = []
    for t in ld.get("track") or []:
        m = re.search(r"/song/(?:[^/?#]+/)?(\d+)", str((t or {}).get("url") or "")) if isinstance(t, dict) else None
        if m and t.get("name"):
            tracks.append({"id": m.group(1), "title": str(t["name"]).strip(), **_artist_fields(""), "duration": _iso_seconds(t.get("duration"))})
    if not tracks:
        return None
    total = ld.get("numTracks")
    return {"title": ld.get("name"), "author": None, "total": total if isinstance(total, int) else None, "tracks": tracks}


def parse_playlist_page(html: str) -> dict:
    found = (_from_server_data(_json_script(html, r'<script[^>]*id="serialized-server-data"[^>]*>(.*?)</script>'))
             or _from_json_ld(_json_script(html, r'<script[^>]*id="?schema:music-playlist"?[^>]*>(.*?)</script>')))
    if not found:
        raise BaixaiError("applemusic_unreadable", _UNREADABLE)
    return found


def fetch_playlist(item_id: str, storefront: str) -> dict:
    raw = _fetch(PLAYLIST_URL.format(sf=storefront, id=item_id), MAX_PAGE_BYTES)
    return parse_playlist_page(raw.decode("utf-8", "replace"))


# ------------------------------------------------------------------ interface do adaptador
def analyze(url: str, detected: platforms.Detected, settings: dict) -> dict:
    kind, item_id, sf = detected.extra["type"], detected.extra["id"], detected.extra["sf"]
    base = {"engine": NAME, "thumbnail": None, "modes": ["audio"], "warnings": [DRM_NOTE], "audio": ytmatch.audio_info()}
    if kind == "song":
        t = fetch_song(item_id, sf)
        return {**base, "kind": "track", "title": label(t), "author": t["artist"], "duration": t["duration"]}
    info = fetch_album(item_id, sf) if kind == "album" else fetch_playlist(item_id, sf)
    tracks = info["tracks"]
    if not tracks:
        raise BaixaiError("empty", "O Apple Music não mostrou nenhuma música neste link (pode estar indisponível na sua região).")
    if info.get("total") and info["total"] > len(tracks):
        base["warnings"].append(f"O Apple Music mostrou {len(tracks)} de {info['total']} músicas; as outras não aparecem sem login ou não estão disponíveis na sua região.")
    tracks = tracks[:MAX_TRACKS]
    entries = [{"index": i, "url": SONG_URL.format(sf=sf, id=t["id"]), "title": label(t), "duration": t["duration"]} for i, t in enumerate(tracks, 1)]
    return {**base, "kind": "playlist", "title": info.get("title"), "author": info.get("author"),
            "entry_count": len(entries), "entries": entries, "truncated": False}


def download(spec: JobSpec, outdir: Path, ctx: RunContext) -> Result:
    det = platforms.detect(spec.url)
    if det is None or det.platform != NAME or det.kind != "track":
        raise BaixaiError("invalid_option", "Para baixar, use o link de uma música do Apple Music (álbuns e playlists viram uma tarefa por música).")
    ctx.progress(None, "downloading", "lendo o Apple Music")
    track = fetch_song(det.extra["id"], det.extra["sf"])
    ctx.check()
    return ytmatch.download_track(NAME, track, spec, outdir, ctx, finder=find_on_youtube)
