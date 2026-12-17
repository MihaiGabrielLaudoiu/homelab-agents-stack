from __future__ import annotations

import pytest

from agentcore.books import BooksClient, _rank_key, _usable, guess_language, normalize_category


def make_client(tmp_path) -> BooksClient:
    return BooksClient(
        prowlarr_api_key="test",
        prowlarr_url="http://127.0.0.1:1",
        qbit_url="http://127.0.0.1:1",
        books_root=str(tmp_path / "books"),
        downloads_root=str(tmp_path / "downloads"),
    )


def make_release(**overrides) -> dict:
    release = {
        "title": "Libro.epub",
        "guid": "g",
        "protocol": "torrent",
        "seeders": 5,
        "language_guess": "desconocido",
        "download_url": "",
        "magnet_url": "magnet:?xt=urn:btih:x",
    }
    release.update(overrides)
    return release


def test_guess_language():
    assert guess_language("Cien años de soledad (Español)") == "es"
    assert guess_language("The Hobbit English Edition") == "en"
    assert guess_language("Amintiri din copilărie - română") == "ro"
    assert guess_language("Frankenstein EPUB") == "desconocido"


def test_normalize_category():
    assert normalize_category("book") == "books"
    assert normalize_category("películas") == "movies"
    assert normalize_category("música") == "music"
    assert normalize_category(None) is None


def test_rank_prefers_title_and_language():
    query = "dune frank herbert"
    exact = {"title": "Dune - Frank Herbert (español)", "language_guess": "es", "seeders": 2}
    wrong_lang = {"title": "Dune Frank Herbert", "language_guess": "en", "seeders": 500}
    assert _rank_key(exact, query, "es") > _rank_key(wrong_lang, query, "es")


def test_usable_book_filters():
    assert _usable(make_release(), "books")
    assert not _usable(make_release(title="Libro audiobook m4b"), "books")
    assert _usable(make_release(title="Libro audiobook m4b"), "audiobooks")
    assert not _usable(make_release(seeders=0), "books")
    assert not _usable(make_release(title="Libro 1080p BluRay x264"), "books")


def test_usable_movies_keeps_video():
    movie = make_release(title="Dune 2021 1080p BluRay x264", category="Movies")
    assert _usable(movie, "movies")


def test_validate_language_blocks_mismatch(tmp_path):
    client = make_client(tmp_path)
    spanish = {"title": "Libro", "language_guess": "es", "guid": "es"}
    unknown = {"title": "Libro", "language_guess": "desconocido", "guid": "xx"}
    assert client.validate_language(spanish, "es")["ok"]
    assert not client.validate_language(spanish, "en")["ok"]
    verdict = client.validate_language(unknown, "en")
    assert not verdict["ok"] and verdict.get("needs_confirmation")


def test_download_media_rejects_before_network(tmp_path):
    client = make_client(tmp_path)
    client._cache["g"] = make_release(language_guess="es")
    assert client.download_media("g", "english")["downloaded"] is False
    with pytest.raises(ValueError):
        client.download_media("g", "english", language="es")
    with pytest.raises(ValueError):
        client.download_media("g", "carpeta_inventada")


def test_organize_moves_ebooks_and_skips_other_files(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "downloads" / "books-agent" / "Libro Ejemplo"
    source.mkdir(parents=True)
    (source / "ejemplo.epub").write_bytes(b"epub")
    (source / "portada.jpg").write_bytes(b"jpg")

    result = client.organize("Libro Ejemplo", "es")

    assert result["moved"] == ["libros_es/ejemplo.epub"]
    assert (tmp_path / "books" / "libros_es" / "ejemplo.epub").exists()
    assert (source / "portada.jpg").exists()


def test_organize_routes_comics_and_manga(tmp_path):
    client = make_client(tmp_path)
    comic = tmp_path / "downloads" / "books-agent" / "Comic"
    manga = tmp_path / "downloads" / "books-agent" / "Manga Vol 1"
    comic.mkdir(parents=True)
    manga.mkdir(parents=True)
    (comic / "numero1.cbz").write_bytes(b"cbz")
    (manga / "tomo1.cbz").write_bytes(b"cbz")

    assert client.organize("Comic", "es")["target_dirs"] == ["comics_es"]
    assert client.organize("Manga Vol 1", "es")["target_dirs"] == ["manga_es"]


def test_organize_from_comics_agent_and_explicit_target(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "downloads" / "comics-agent" / "Comic Uno"
    source.mkdir(parents=True)
    (source / "uno.cbz").write_bytes(b"cbz")
    assert client.organize("Comic Uno", target="comics_es")["moved"] == ["comics_es/uno.cbz"]

    book = tmp_path / "downloads" / "books-agent" / "Novela"
    book.mkdir(parents=True)
    (book / "novela.epub").write_bytes(b"epub")
    assert client.organize("Novela", target="english")["moved"] == ["english/novela.epub"]


def test_organize_video_target_reports_path_without_moving(tmp_path):
    client = make_client(tmp_path)
    source = tmp_path / "downloads" / "movies-agent" / "Una Pelicula"
    source.mkdir(parents=True)
    (source / "peli.mkv").write_bytes(b"mkv")

    result = client.organize("Una Pelicula", target="peliculas")

    assert result["moved"] == []
    assert result["download_path"].endswith("movies-agent/Una Pelicula")
    assert (source / "peli.mkv").exists()


def test_organize_rejects_path_traversal(tmp_path):
    client = make_client(tmp_path)
    with pytest.raises(ValueError):
        client.organize("../escape", "en")
    with pytest.raises(ValueError):
        client.organize("sub/dir", "en")
