"""Apple Music: reconhecimento de links, leitura dos metadados públicos e entrega ao YouTube (sem rede)."""
import json
from types import SimpleNamespace

import pytest

from baixai_helper import platforms, terminal
from baixai_helper.engines import applemusic as am
from baixai_helper.engines import ytdlp
from baixai_helper.engines.base import JobSpec, Result
from baixai_helper.errors import BaixaiError

SONG = {"wrapperType": "track", "kind": "song", "trackId": 111, "trackName": "Cancao Inventada", "artistName": "Earth, Wind & Fire",
        "trackTimeMillis": 215_000, "discNumber": 1, "trackNumber": 1, "collectionName": "Disco Exemplo"}
ALBUM_RESULTS = [
    {"wrapperType": "collection", "collectionType": "Album", "collectionId": 900, "collectionName": "Disco Exemplo", "artistName": "Banda Exemplo", "trackCount": 4},
    {**SONG, "trackId": 3, "trackName": "Faixa Tres", "artistName": "Banda Exemplo", "discNumber": 2, "trackNumber": 1},
    {**SONG, "trackId": 1, "trackName": "Faixa Um", "artistName": "Banda Exemplo", "trackNumber": 1},
    {"wrapperType": "track", "kind": "music-video", "trackId": 9, "trackName": "Clipe", "artistName": "Banda Exemplo"},
    {**SONG, "trackId": 2, "trackName": "Faixa Dois", "artistName": "Banda Exemplo", "trackNumber": 2, "trackTimeMillis": 0},
]


def lockup(sid, title, artist, ms, kind="song"):
    return {"id": f"t{sid}", "title": title, "artistName": artist, "duration": ms,
            "contentDescriptor": {"kind": kind, "identifiers": {"storeAdamID": str(sid)}}}


def page_html(tracks, total=None, title="Lista Exemplo", curator="Curador Exemplo"):
    header = {"title": title, "subtitleLinks": [{"title": curator}], "trackCount": total if total is not None else len(tracks)}
    data = {"data": [{"data": {"sections": [
        {"id": "header", "itemKind": "containerDetailHeaderLockup", "items": [header]},
        {"id": "track-list", "itemKind": "trackLockup", "items": tracks},
        {"id": "artists", "itemKind": "bubbleLockup", "items": [{"title": "Alguem", "contentDescriptor": {"kind": "artist"}}]},
    ]}}]}
    return f'<html><script type="application/json" id="serialized-server-data">{json.dumps(data)}</script></html>'


# ---------------------------------------------------------------- links
@pytest.mark.parametrize("url, kind, extra", [
    ("https://music.apple.com/br/song/cancao-inventada/1844932150", "track", {"sf": "br", "type": "song", "id": "1844932150"}),
    ("https://music.apple.com/us/song/1844932150", "track", {"sf": "us", "type": "song", "id": "1844932150"}),
    ("https://music.apple.com/br/album/disco/617154241?i=617154353", "track", {"sf": "br", "type": "song", "id": "617154353"}),
    ("https://music.apple.com/br/album/1989/1440935467?l=en-GB", "playlist", {"sf": "br", "type": "album", "id": "1440935467"}),
    ("https://music.apple.com/album/disco/617154241", "playlist", {"sf": "us", "type": "album", "id": "617154241"}),
    ("https://music.apple.com/us/playlist/todays-hits/pl.f4d106fed2bd41149aaacabb233eb5eb", "playlist",
     {"sf": "us", "type": "playlist", "id": "pl.f4d106fed2bd41149aaacabb233eb5eb"}),
    ("https://music.apple.com/BR/playlist/minha-lista/pl.u-mJy81kKCzZJdNN", "playlist", {"sf": "br", "type": "playlist", "id": "pl.u-mJy81kKCzZJdNN"}),
    ("https://geo.music.apple.com/us/album/disco/617154241?i=617154353", "track", {"sf": "us", "type": "song", "id": "617154353"}),
    ("https://embed.music.apple.com/us/album/disco/617154241", "playlist", {"sf": "us", "type": "album", "id": "617154241"}),
    ("https://itunes.apple.com/us/album/disco/id617154241?i=617154353", "track", {"sf": "us", "type": "song", "id": "617154353"}),
])
def test_links_suportados(url, kind, extra):
    d = platforms.detect(url)
    assert d.platform == "applemusic" and d.label == "Apple Music" and d.supported and d.kind == kind and d.engines == ("applemusic",)
    assert d.extra == extra


@pytest.mark.parametrize("url, needle", [
    ("https://music.apple.com/br/music-video/clipe/1234567", "Clipes"),
    ("https://music.apple.com/br/library/playlist/p.EYWrr2rfmKOL9qX", "Compartilhar"),
    ("https://music.apple.com/library/albums/l.abc123", "Compartilhar"),
    ("https://music.apple.com/br/artist/banda/1384373733", "música, álbum ou playlist"),
    ("https://music.apple.com/br/station/radio/ra.978194965", "música, álbum ou playlist"),
    ("https://music.apple.com/br/album/disco/abc", "música, álbum ou playlist"),
    ("https://music.apple.com/br/playlist/lista/123", "música, álbum ou playlist"),
    ("https://music.apple.com/br/browse", "música, álbum ou playlist"),
    ("https://itunes.apple.com/us/app/aplicativo/id123456", "música, álbum ou playlist"),
])
def test_links_nao_suportados_explicam(url, needle):
    d = platforms.detect(url)
    assert d.platform == "applemusic" and not d.supported and needle in d.note


def test_dominio_imitador_nao_e_apple_music():
    assert platforms.detect("https://music.apple.com.example.net/us/song/x/123") is None
    assert platforms.detect("https://notmusic.apple.com.br/us/song/x/123") is None
    assert platforms.detect("https://www.apple.com/br/apple-music/") is None


# ---------------------------------------------------------------- API pública do iTunes
def test_musica_mantem_o_artista_inteiro():
    t = am.track_from_result(SONG)
    assert t == {"id": "111", "title": "Cancao Inventada", "artist": "Earth, Wind & Fire", "artists": ["Earth, Wind & Fire"],
                 "match_artists": ["Earth, Wind & Fire", "Earth"], "duration": 215.0}
    assert am.label(t) == "Earth, Wind & Fire - Cancao Inventada"
    assert am.ytmatch.search_query(t) == "Earth, Wind & Fire Cancao Inventada"  # não corta "Earth" na vírgula


def test_album_em_ordem_sem_clipes_e_duracao_zero_vira_none():
    info = am.album_from_results(am.parse_lookup(json.dumps({"resultCount": 5, "results": ALBUM_RESULTS})))
    assert info["title"] == "Disco Exemplo" and info["author"] == "Banda Exemplo" and info["total"] is None
    assert [t["title"] for t in info["tracks"]] == ["Faixa Um", "Faixa Dois", "Faixa Tres"]  # disco 1 antes do disco 2
    assert info["tracks"][1]["duration"] is None


@pytest.mark.parametrize("text", ["nao e json", "{}", '{"results": "x"}'])
def test_resposta_ilegivel_da_erro_claro(text):
    with pytest.raises(BaixaiError) as e:
        am.parse_lookup(text)
    assert e.value.code == "applemusic_unreadable"


def test_musica_fora_da_loja_do_link_tenta_a_dos_eua(monkeypatch):
    calls = []

    def fake_lookup(item_id, sf, songs=False):
        calls.append(sf)
        return [SONG] if sf == "us" else []

    monkeypatch.setattr(am, "lookup", fake_lookup)
    assert am.fetch_song("111", "br")["title"] == "Cancao Inventada" and calls == ["br", "us"]
    calls.clear()
    monkeypatch.setattr(am, "lookup", lambda *a, **k: calls.append(a[1]) or [])
    with pytest.raises(BaixaiError) as e:
        am.fetch_song("111", "us")
    assert e.value.code == "unavailable" and calls == ["us"]  # não repete a mesma loja


class FakeResp:
    def __init__(self, status, body=b""):
        self.status, self._body = status, body

    def read(self, n=65536):
        out, self._body = self._body[:n], self._body[n:]
        return out

    def close(self):
        pass


def test_limite_de_consultas_espera_e_tenta_de_novo(monkeypatch):
    seq = [FakeResp(429), FakeResp(403), FakeResp(200, b'{"results": []}')]
    waits = []
    monkeypatch.setattr(am, "safe_open", lambda url, timeout: seq.pop(0))
    monkeypatch.setattr(am, "_sleep", waits.append)
    assert am.lookup("1", "br") == [] and waits == [2, 6]

    monkeypatch.setattr(am, "safe_open", lambda url, timeout: FakeResp(429))
    with pytest.raises(BaixaiError) as e:
        am.lookup("1", "br")
    assert e.value.code == "rate_limited" and e.value.retryable

    def drop_once(url, timeout, state={"n": 0}):
        state["n"] += 1
        if state["n"] == 1:
            raise BaixaiError("network", "Falha de conexão com o servidor.", retryable=True)
        return FakeResp(200, b'{"results": []}')

    waits.clear()
    monkeypatch.setattr(am, "safe_open", drop_once)
    assert am.lookup("1", "br") == [] and waits == [2]

    monkeypatch.setattr(am, "safe_open", lambda url, timeout: FakeResp(404))
    with pytest.raises(BaixaiError) as e:
        am.fetch_playlist("pl.x", "br")
    assert e.value.code == "unavailable" and "404" in e.value.message


def test_consulta_usa_a_loja_e_monta_a_url_certa(monkeypatch):
    seen = []
    monkeypatch.setattr(am, "safe_open", lambda url, timeout: seen.append(url) or FakeResp(200, b'{"results": []}'))
    am.lookup("617154241", "br", songs=True)
    assert seen == ["https://itunes.apple.com/lookup?id=617154241&country=br&entity=song&limit=200"]


# ---------------------------------------------------------------- página pública da playlist
def test_playlist_le_titulo_curador_e_musicas_e_pula_clipes():
    html = page_html([lockup(1, "Faixa Um", "Banda A", 180_000), lockup(2, "Clipe", "Banda B", 200_000, kind="musicVideo"),
                      lockup(3, "Faixa Tres", "Banda C & Banda D", 0), {"id": "lixo"}, "nao e dict"])
    info = am.parse_playlist_page(html)
    assert info["title"] == "Lista Exemplo" and info["author"] == "Curador Exemplo" and info["total"] == 5
    assert [(t["id"], t["artist"], t["duration"]) for t in info["tracks"]] == [("1", "Banda A", 180.0), ("3", "Banda C & Banda D", None)]


def test_playlist_sem_dados_do_servidor_usa_schema_org():
    ld = {"@type": "MusicPlaylist", "name": "Lista LD", "numTracks": 2, "track": [
        {"@type": "MusicRecording", "name": "Faixa Um", "url": "https://music.apple.com/us/song/faixa-um/123", "duration": "PT3M52S"},
        {"@type": "MusicRecording", "name": "Faixa Longa", "url": "https://music.apple.com/us/song/456", "duration": "PT1H0M5S"},
        {"@type": "MusicRecording", "name": "Sem link"}]}
    html = f'<script id=schema:music-playlist type="application/ld+json">{json.dumps(ld)}</script>'
    info = am.parse_playlist_page(html)
    assert info["title"] == "Lista LD" and [(t["id"], t["duration"]) for t in info["tracks"]] == [("123", 232.0), ("456", 3605.0)]


@pytest.mark.parametrize("html", ["<html>sem dados</html>", '<script id="serialized-server-data">{nao e json</script>',
                                  page_html([])])
def test_pagina_ilegivel_da_erro_claro(html):
    with pytest.raises(BaixaiError) as e:
        am.parse_playlist_page(html)
    assert e.value.code == "applemusic_unreadable"


# ---------------------------------------------------------------- análise
def test_analise_de_album_vira_lista_de_musicas(monkeypatch):
    monkeypatch.setattr(am, "lookup", lambda i, sf, songs=False: ALBUM_RESULTS)
    a = am.analyze("u", platforms.detect("https://music.apple.com/br/album/disco/900"), {})
    assert a["kind"] == "playlist" and a["modes"] == ["audio"] and a["entry_count"] == 3 and a["title"] == "Disco Exemplo"
    assert a["entries"][0] == {"index": 1, "url": "https://music.apple.com/br/song/1", "title": "Banda Exemplo - Faixa Um", "duration": 215.0}
    assert any("DRM" in w for w in a["warnings"]) and not any(" de 4 " in w for w in a["warnings"])
    assert platforms.detect(a["entries"][0]["url"]).kind == "track"  # cada item vira uma tarefa de música


def test_album_fora_da_loja_do_link_tenta_a_dos_eua(monkeypatch):
    calls = []
    monkeypatch.setattr(am, "lookup", lambda i, sf, songs=False: calls.append(sf) or (ALBUM_RESULTS if sf == "us" else []))
    assert len(am.fetch_album("900", "br")["tracks"]) == 3 and calls == ["br", "us"]
    calls.clear()
    monkeypatch.setattr(am, "lookup", lambda i, sf, songs=False: calls.append(sf) or [])
    with pytest.raises(BaixaiError) as e:
        am.analyze("u", platforms.detect("https://music.apple.com/br/album/disco/900"), {})
    assert e.value.code == "empty" and calls == ["br", "us"]


def test_analise_de_playlist_avisa_quando_faltam_musicas(monkeypatch):
    monkeypatch.setattr(am, "_fetch", lambda url, n: page_html([lockup(1, "Faixa Um", "Banda A", 180_000)], total=250).encode())
    a = am.analyze("u", platforms.detect("https://music.apple.com/br/playlist/lista/pl.abc"), {})
    assert a["entry_count"] == 1 and any("1 de 250" in w for w in a["warnings"])


def test_analise_de_musica(monkeypatch):
    monkeypatch.setattr(am, "lookup", lambda i, sf, songs=False: [SONG])
    a = am.analyze("u", platforms.detect("https://music.apple.com/br/song/x/111"), {})
    assert a["kind"] == "track" and a["title"] == "Earth, Wind & Fire - Cancao Inventada" and a["duration"] == 215.0


# ---------------------------------------------------------------- download: busca e entrega ao yt-dlp com o nome do Apple Music
def test_download_resolve_no_youtube_e_nomeia_pelo_apple_music(monkeypatch, tmp_path):
    monkeypatch.setattr(am, "lookup", lambda i, sf, songs=False: [SONG])
    monkeypatch.setattr(am, "find_on_youtube", lambda t, s: ({"url": "https://www.youtube.com/watch?v=vid3", "title": "Cancao Inventada",
                                                                "channel": "Earth, Wind & Fire - Topic", "duration": 215}, 7))
    got = {}

    def fake_download(spec, outdir, ctx):
        got["spec"] = spec
        return Result(files=[tmp_path / "x.mp3"])

    monkeypatch.setattr(ytdlp, "download", fake_download)

    class Ctx:
        settings: dict = {}
        def progress(self, *a, **k): pass
        def check(self): pass
        def log(self, line): pass

    spec = JobSpec("j1", "https://music.apple.com/br/album/disco/900?i=111", "applemusic", "applemusic", "audio", {"audio_format": "mp3"}, {})
    res = am.download(spec, tmp_path, Ctx())
    inner = got["spec"]
    assert inner.url == "https://www.youtube.com/watch?v=vid3" and inner.engine == "ytdlp" and inner.mode == "audio"
    assert inner.meta["filename"] == "Earth, Wind & Fire - Cancao Inventada"
    assert any("Áudio do YouTube" in n for n in res.notes) and any("incerta" in n for n in res.notes)
    assert res.title == "Earth, Wind & Fire - Cancao Inventada" and res.author == "Earth, Wind & Fire"


def test_download_de_album_inteiro_e_recusado(tmp_path):
    spec = JobSpec("j1", "https://music.apple.com/br/album/disco/900", "applemusic", "applemusic", "audio", {}, {})
    with pytest.raises(BaixaiError) as e:
        am.download(spec, tmp_path, None)
    assert e.value.code == "invalid_option"


def test_terminal_escolhe_audio_para_apple_music():
    class Svc:
        def analyze(self, url):
            return {"url": url, "title": "x", "modes": ["audio"], "warnings": [], "defaults": {"default_height": 1080, "default_mp3_bitrate": 192, "default_image_format": "original"}}

    a = SimpleNamespace(audio=False, imagem=False, qualidade=None, pasta=None, bitrate=None, original=False, formato_imagem=None, tudo=False, itens=None, detalhes=False)
    (_, mode, opts, _), = terminal.plan(Svc(), "https://music.apple.com/br/song/x/111", a)
    assert mode == "audio" and opts["audio_format"] == "mp3"


def test_fila_aceita_apple_music_so_em_audio():
    from baixai_helper.service import Service

    svc = Service()
    with pytest.raises(BaixaiError):
        svc.queue.enqueue("https://music.apple.com/br/song/x/111", "video", {})
    job = svc.queue.enqueue("https://music.apple.com/br/song/x/111", "audio", {})["job"]
    assert job["engine"] == "applemusic" and job["platform"] == "applemusic"
    svc.queue.cancel(job["id"])


# ---------------------------------------------------------------- escolha no YouTube com os nomes do Apple Music
def cand(i, title, channel, duration):
    return {"id": f"vid{i}", "title": title, "channel": channel, "duration": duration}


def test_parceria_vale_o_canal_do_primeiro_artista():
    t = am.track_from_result({**SONG, "trackName": "BbY WOW", "artistName": "KAROL G, Judeline & rusowsky", "trackTimeMillis": 226_000})
    assert t["match_artists"] == ["KAROL G, Judeline & rusowsky", "KAROL G"]
    best, sc = am.ytmatch.pick_best(t, [cand(1, "KAROL G, Judeline, rusowsky - BbY WOW (Visualizer)", "KAROL G", 226),
                                        cand(2, "BbY WOW - KAROL G (Lyrics)", "Letras Hoje", 226)])
    assert best["id"] == "vid1" and sc >= am.ytmatch.STRONG_SCORE


def test_versao_sem_bateria_perde_para_a_original():
    t = am.track_from_result({**SONG, "trackName": "Give Life Back to Music", "artistName": "Daft Punk", "trackTimeMillis": 274_403})
    best, _ = am.ytmatch.pick_best(t, [cand(1, "Daft Punk - Give Life Back to Music (Drumless Edition) (Official Audio)", "Daft Punk", 276),
                                       cand(2, "Daft Punk - Give Life Back to Music (Official Audio)", "Daft Punk", 275)])
    assert best["id"] == "vid2"


def test_remix_e_extended_mix_entram_na_busca():
    q = am.ytmatch.search_query
    assert q({"title": "Bugatti (CID Extended Remix)", "artists": ["Tiga"]}) == "Tiga Bugatti CID Extended Remix"
    assert q({"title": "Get Messy (Extended Mix)", "artists": ["Mishell & Toni B"]}) == "Mishell & Toni B Get Messy Extended Mix"
    assert q({"title": "Nome (feat. Outra) - Remastered 2011", "artists": ["Banda"]}) == "Banda Nome"  # feat. e remaster ficam fora
    assert q({"title": "Goddess (Extended)", "artists": ["Tiger Stripes"]}) == "Tiger Stripes Goddess Extended"
