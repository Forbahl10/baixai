"""Registro de plataformas: reconhece o link, o tipo de conteúdo e os mecanismos candidatos.

Somente hosts conhecidos vão para yt-dlp/gallery-dl (o extrator genérico do yt-dlp fica
desligado). Links de outros servidores só são aceitos se forem mídia direta (ver engines/direct.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit


@dataclass(frozen=True)
class Detected:
    platform: str  # id: youtube, instagram, tiktok, twitter, soundcloud, spotify, applemusic, direct
    label: str
    kind: str  # video | playlist | channel | post | photo | track | profile | unknown
    engines: tuple[str, ...]  # ordem de tentativa
    supported: bool = True
    note: str | None = None
    extra: dict = field(default_factory=dict)


_HOSTS = {
    "youtube": ("youtube.com", "youtu.be", "youtube-nocookie.com"),
    "instagram": ("instagram.com",),
    "tiktok": ("tiktok.com",),
    "twitter": ("twitter.com", "x.com"),
    "soundcloud": ("soundcloud.com",),
    "spotify": ("open.spotify.com", "play.spotify.com"),
    "applemusic": ("music.apple.com", "itunes.apple.com"),
}
LABELS = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok", "twitter": "X (Twitter)", "soundcloud": "SoundCloud", "spotify": "Spotify",
          "applemusic": "Apple Music", "direct": "Link direto"}


def platform_of_host(host: str) -> str | None:
    host = host.lower().rstrip(".")
    for pid, domains in _HOSTS.items():
        if any(host == d or host.endswith("." + d) for d in domains):
            return pid
    return None


def detect(url: str) -> Detected | None:
    """Retorna None quando o host não é de uma plataforma conhecida."""
    sp = urlsplit(url)
    host = (sp.hostname or "").lower()
    pid = platform_of_host(host)
    if pid is None:
        return None
    path = sp.path or "/"
    q = parse_qs(sp.query)
    label = LABELS[pid]

    if pid == "youtube":
        if host.endswith("youtu.be") and len(path) > 1:
            return Detected(pid, label, "video", ("ytdlp",))
        if path.startswith(("/watch", "/shorts/", "/live/", "/embed/")) or "v" in q and path.startswith("/watch"):
            note = "O link também pertence a uma playlist; só este vídeo será analisado." if "list" in q else None
            return Detected(pid, label, "video", ("ytdlp",), note=note)
        if path.startswith("/playlist") and "list" in q:
            return Detected(pid, label, "playlist", ("ytdlp",))
        if re.match(r"^/(@|channel/|c/|user/)", path):
            return Detected(pid, label, "channel", ("ytdlp",), note="Páginas de canal podem ter milhares de vídeos.")
        return Detected(pid, label, "unknown", (), supported=False, note="Esse tipo de link do YouTube não é reconhecido. Use o link de um vídeo ou playlist.")

    if pid == "instagram":
        if re.match(r"^/(reel|reels|tv)/", path):
            return Detected(pid, label, "video", ("ytdlp", "gallerydl"))
        if re.match(r"^/([^/]+/)?p/", path):
            return Detected(pid, label, "post", ("gallerydl", "ytdlp"))
        if path.startswith("/stories/"):
            return Detected(pid, label, "unknown", (), supported=False, note="Stories exigem login, que não é suportado no MVP.")
        return Detected(pid, label, "unknown", (), supported=False, note="Use o link de uma publicação (/p/...) ou de um reel (/reel/...).")

    if pid == "tiktok":
        if "/photo/" in path:
            return Detected(pid, label, "photo", ("gallerydl", "ytdlp"))
        if "/video/" in path or host.split(".")[0] in ("vm", "vt") or path.startswith("/t/"):
            return Detected(pid, label, "video", ("ytdlp", "gallerydl"))
        return Detected(pid, label, "unknown", (), supported=False, note="Use o link de um vídeo (/@usuario/video/...) ou foto do TikTok.")

    if pid == "twitter":
        if re.match(r"^/[^/]+/status(es)?/\d+", path) or re.match(r"^/i/web/status/\d+", path):
            return Detected(pid, label, "post", ("ytdlp", "gallerydl"))
        return Detected(pid, label, "unknown", (), supported=False, note="Use o link de um post (…/status/…).")

    if pid == "soundcloud":
        parts = [p for p in path.split("/") if p]
        if host.startswith("on."):
            return Detected(pid, label, "track", ("ytdlp",))
        if len(parts) >= 3 and parts[1] == "sets":
            return Detected(pid, label, "playlist", ("ytdlp",))
        if len(parts) == 2 and parts[1] not in ("tracks", "likes", "reposts", "albums", "sets", "popular-tracks"):
            return Detected(pid, label, "track", ("ytdlp",))
        return Detected(pid, label, "unknown", (), supported=False, note="Use o link de uma faixa ou de um set do SoundCloud.")

    if pid == "spotify":
        m = re.match(r"^/(?:intl-[a-z]{2}(?:-[a-zA-Z]{2})?/)?(track|album|playlist|episode|show|artist)/([A-Za-z0-9]{22})/?$", path)
        if m and m.group(1) in ("track", "album", "playlist"):
            return Detected(pid, label, "track" if m.group(1) == "track" else "playlist", ("spotify",), extra={"type": m.group(1), "id": m.group(2)})
        if m and m.group(1) in ("episode", "show"):
            return Detected(pid, label, "unknown", (), supported=False, note="Podcasts do Spotify não são suportados. Se o podcast também estiver no YouTube ou tiver um feed RSS, use esse link.")
        return Detected(pid, label, "unknown", (), supported=False, note="Use o link de uma música, álbum ou playlist do Spotify (open.spotify.com/track/...).")

    if pid == "applemusic":
        m = re.match(r"^/(?:([A-Za-z]{2})/)?([a-z-]+)/(?:[^/]+/)?(id\d+|\d+|pl\.[A-Za-z0-9-]+)/?$", path)
        typ, item_id = (m.group(2), m.group(3).removeprefix("id")) if m else ("", "")
        extra = {"sf": (m.group(1) or "us").lower()} if m else {}
        song_in_album = (q.get("i") or [""])[0]
        if typ == "album" and item_id.isdigit() and song_in_album.isdigit():  # música aberta dentro do álbum (...?i=123)
            return Detected(pid, label, "track", ("applemusic",), extra={**extra, "type": "song", "id": song_in_album})
        if (typ in ("song", "album") and item_id.isdigit()) or (typ == "playlist" and item_id.startswith("pl.")):
            return Detected(pid, label, "track" if typ == "song" else "playlist", ("applemusic",), extra={**extra, "type": typ, "id": item_id})
        if re.match(r"^/(?:[A-Za-z]{2}/)?library/", path):
            return Detected(pid, label, "unknown", (), supported=False, note="Esse link é da sua biblioteca, que é privada. No app Música, abra a playlist, "
                            "toque em ••• → Compartilhar → Copiar link e use esse link (music.apple.com/.../playlist/...pl.u-...).")
        if typ == "music-video":
            return Detected(pid, label, "unknown", (), supported=False, note="Clipes do Apple Music não são suportados. Use o link da música ou o do clipe no YouTube.")
        return Detected(pid, label, "unknown", (), supported=False, note="Use o link de uma música, álbum ou playlist do Apple Music (music.apple.com/...).")

    return None


def is_compatible_link(url: str) -> bool:
    """Usado pelo menu de contexto (a mesma regra existe na extensão)."""
    d = detect(url)
    return bool(d and d.supported)
