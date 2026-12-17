from __future__ import annotations

import os
import re
import shutil
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path

import httpx

EBOOK_EXTS = {".epub", ".pdf", ".mobi", ".azw3", ".fb2", ".cbz", ".cbr"}
COMIC_EXTS = {".cbz", ".cbr"}
LANGUAGE_DIRS = {"es": "libros_es", "en": "english", "ro": "rumano", "desconocido": "libros"}
CATEGORY = "books-agent"

MEDIA_CATEGORIES = {
    "books": "7000",
    "comics": "7030",
    "manga": "7030",
    "audiobooks": "3030",
    "movies": "2000",
    "tv": "5000",
    "anime": "5070",
    "music": "3000",
}
_CATEGORY_ALIASES = {
    "book": "books", "books": "books", "ebook": "books", "ebooks": "books", "libro": "books", "libros": "books",
    "comic": "comics", "comics": "comics", "comic_es": "comics", "comics_es": "comics",
    "manga": "manga", "manga_es": "manga",
    "audiobook": "audiobooks", "audiobooks": "audiobooks", "audiolibro": "audiobooks", "audiolibros": "audiobooks",
    "movie": "movies", "movies": "movies", "film": "movies", "films": "movies", "pelicula": "movies", "peliculas": "movies", "películas": "movies",
    "tv": "tv", "series": "tv", "show": "tv", "shows": "tv",
    "anime": "anime",
    "music": "music", "musica": "music", "música": "music",
}
AGENT_CATEGORIES = tuple(f"{name}-agent" for name in MEDIA_CATEGORIES)

TARGETS = {
    "libros_es": ("books", "es"),
    "english": ("books", "en"),
    "rumano": ("books", "ro"),
    "comics_es": ("comics", "es"),
    "manga_es": ("manga", "es"),
    "peliculas": ("movies", None),
    "series": ("tv", None),
    "anime": ("anime", None),
    "musica": ("music", None),
}
BOOK_TARGETS = {"libros_es", "english", "rumano", "comics_es", "manga_es"}
VIDEO_TARGETS = {"peliculas", "series", "anime", "musica"}

_LANG_ALIASES = {
    "es": "es", "spa": "es", "spanish": "es", "español": "es", "espanol": "es", "castellano": "es",
    "en": "en", "eng": "en", "english": "en", "inglés": "en", "ingles": "en",
    "ro": "ro", "ron": "ro", "rumano": "ro", "romanian": "ro", "română": "ro", "romana": "ro",
    "": "desconocido", "desconocido": "desconocido", "unknown": "desconocido",
}
_LANG_PATTERNS = (
    ("ro", re.compile(r"\b(română|romana|romanian|ro)\b", re.IGNORECASE)),
    ("es", re.compile(r"\b(español|espanol|spanish|castellano|es)\b", re.IGNORECASE)),
    ("en", re.compile(r"\b(english|inglés|ingles|en)\b", re.IGNORECASE)),
)
_AUDIOBOOK = re.compile(r"\b(audiobook|audio\s*book|audiolibro|audiolibros|m4b)\b", re.IGNORECASE)
_VIDEO = re.compile(
    r"\b(2160p|1080p|720p|480p|bluray|blu-ray|web-dl|webrip|hdtv|dvdrip|x264|x265|h264|hevc)\b",
    re.IGNORECASE,
)
_EBOOK_MARK = re.compile(r"\b(epub|pdf|mobi|azw3|fb2|cbz|cbr|ebook|e-book|libro)\b", re.IGNORECASE)
_MANGA = re.compile(r"\b(manga|manhwa|manhua|tomo|volumen)\b", re.IGNORECASE)


def normalize_language(value: str | None) -> str:
    return _LANG_ALIASES.get((value or "").strip().lower(), "desconocido")


def normalize_category(value: str | None) -> str | None:
    if value is None or not str(value).strip():
        return None
    return _CATEGORY_ALIASES.get(str(value).strip().lower())


def guess_language(text: str) -> str:
    for language, pattern in _LANG_PATTERNS:
        if pattern.search(text or ""):
            return language
    return "desconocido"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _rank_key(release: dict, query: str, wanted: str, category: str | None = None) -> float:
    title = _norm(release["title"])
    wanted_norm = _norm(query)
    score = 0.0
    if wanted_norm and wanted_norm in title:
        score += 50
    query_tokens = set(wanted_norm.split())
    title_tokens = set(title.split())
    if query_tokens:
        score += 40 * len(query_tokens & title_tokens) / len(query_tokens)
    if wanted and wanted != "desconocido":
        guess = release.get("language_guess") or "desconocido"
        if guess == wanted:
            score += 30
        elif guess != "desconocido":
            score -= 40
    if category in ("books", "comics", "manga") and _EBOOK_MARK.search(release["title"]):
        score += 8
    if category == "audiobooks" and _AUDIOBOOK.search(release["title"]):
        score += 20
    if category in ("movies", "tv", "anime") and _VIDEO.search(release["title"]):
        score += 10
    if category == "manga" and _MANGA.search(release["title"]):
        score += 12
    seeders = release.get("seeders") or 0
    score += min(seeders, 100) / 20
    return score


def _usable(release: dict, category: str | None = None, include_audiobooks: bool = False) -> bool:
    title = release.get("title") or ""
    if not title:
        return False
    if not (release.get("guid") or release.get("download_url") or release.get("magnet_url")):
        return False
    if (release.get("protocol") or "torrent").lower() == "torrent" and (release.get("seeders") or 0) <= 0:
        return False
    if category in ("books", "comics", "manga"):
        if _VIDEO.search(title):
            return False
        if not include_audiobooks and _AUDIOBOOK.search(title):
            return False
    return True


def _safe_child(root: Path, name: str) -> Path:
    clean = (name or "").strip()
    if not clean or clean in (".", "..") or Path(clean).name != clean or "/" in clean or "\\" in clean:
        raise ValueError("nombre de descarga inválido")
    root_resolved = root.resolve()
    candidate = (root_resolved / clean).resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise ValueError("ruta fuera del directorio de descargas")
    return candidate


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 1000):
        candidate = path.with_name(f"{path.stem} ({index}){path.suffix}")
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"no se pudo encontrar un nombre libre para {path.name}")


class BooksClient:
    """Generic Prowlarr search + qBittorrent downloads + library filing."""

    def __init__(
        self,
        prowlarr_url: str | None = None,
        prowlarr_api_key: str | None = None,
        qbit_url: str | None = None,
        books_root: str | None = None,
        downloads_root: str | None = None,
        timeout: float = 30.0,
    ) -> None:
        self.prowlarr_url = (prowlarr_url or os.environ.get("PROWLARR_URL") or "http://prowlarr:9696").rstrip("/")
        self.qbit_url = (qbit_url or os.environ.get("QBIT_URL") or "http://qbittorrent:8085").rstrip("/")
        self.api_key = prowlarr_api_key or self._load_api_key()
        self.books_root = Path(books_root or os.environ.get("BOOKS_ROOT") or "/books")
        self.downloads_root = Path(downloads_root or os.environ.get("DOWNLOADS_ROOT") or "/downloads")
        self._http = httpx.Client(timeout=timeout, follow_redirects=True)
        self._cache: dict[str, dict] = {}
        self.last_error = ""

    @staticmethod
    def _load_api_key() -> str:
        if os.environ.get("PROWLARR_API_KEY"):
            return os.environ["PROWLARR_API_KEY"]
        path = os.environ.get("PROWLARR_CONFIG", "/prowlarr-config/config.xml")
        try:
            node = ET.parse(path).getroot().find(".//ApiKey")
        except (OSError, ET.ParseError):
            return ""
        return (node.text or "").strip() if node is not None else ""

    # -- search ---------------------------------------------------------
    def search_media(
        self,
        query: str,
        category: str | None = None,
        language: str | None = None,
        limit: int = 10,
        include_audiobooks: bool = False,
    ) -> list[dict]:
        query = (query or "").strip()
        if not query:
            raise ValueError("la búsqueda necesita un título")
        if not self.api_key:
            raise RuntimeError("falta PROWLARR_API_KEY o el config.xml de Prowlarr")
        category_key = normalize_category(category)
        if category and category_key is None:
            raise ValueError(f"categoría desconocida: {category}")
        wanted = normalize_language(language)
        category_id = MEDIA_CATEGORIES.get(category_key) if category_key else None
        raw = self._request_search(query, category_id)
        if not raw and category_id:
            raw = self._request_search(query, None)
        candidates = [self._normalize(item) for item in raw if isinstance(item, dict)]
        candidates = [item for item in candidates if _usable(item, category_key, include_audiobooks)]
        if wanted != "desconocido":
            candidates = [item for item in candidates if item["language_guess"] in (wanted, "desconocido")]
        candidates.sort(key=lambda item: _rank_key(item, query, wanted, category_key), reverse=True)
        seen: set[str] = set()
        unique = []
        for item in candidates:
            if item["guid"] in seen:
                continue
            seen.add(item["guid"])
            unique.append(item)
        top = unique[: max(1, min(int(limit), 50))]
        if len(self._cache) > 200:
            self._cache.clear()
        self._cache.update({item["guid"]: item for item in top})
        return top

    def search(
        self,
        query: str,
        language: str | None = None,
        limit: int = 10,
        include_audiobooks: bool = False,
    ) -> list[dict]:
        """Book-only wrapper over search_media."""
        return self.search_media(
            query, category="books", language=language, limit=limit, include_audiobooks=include_audiobooks
        )

    def search_books(self, query: str, language: str | None = None, limit: int = 10) -> list[dict]:
        return self.search(query, language=language, limit=limit)

    def _request_search(self, query: str, category_id: str | None) -> list[dict]:
        params = {"query": query, "type": "search", "limit": 40}
        if category_id:
            params["categories"] = category_id
        response = self._http.get(
            f"{self.prowlarr_url}/api/v1/search",
            params=params,
            headers={"X-Api-Key": self.api_key},
        )
        if response.status_code >= 400:
            raise RuntimeError(f"Prowlarr respondió HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError("Prowlarr devolvió una respuesta no JSON") from exc
        if isinstance(payload, list):
            return payload
        message = payload.get("message") or payload.get("description") or "búsqueda fallida"
        self.last_error = str(message).splitlines()[0][:300]
        return []

    @staticmethod
    def _normalize(raw: dict) -> dict:
        categories = raw.get("categories") or []
        category = ""
        if categories and isinstance(categories[0], dict):
            category = categories[0].get("name") or ""
        title = (raw.get("title") or "").strip()
        return {
            "title": title,
            "indexer": raw.get("indexer") or "",
            "size_gb": round(int(raw.get("size") or 0) / 1_000_000_000, 3),
            "seeders": raw.get("seeders"),
            "language_guess": guess_language(title),
            "guid": str(raw.get("guid") or ""),
            "download_url": raw.get("downloadUrl") or "",
            "magnet_url": raw.get("magnetUrl") or "",
            "category": category,
            "protocol": raw.get("protocol") or "torrent",
        }

    def get(self, guid: str) -> dict | None:
        return self._cache.get(str(guid))

    def _resolve(self, release: dict | str) -> dict:
        if isinstance(release, dict):
            return release
        found = self.get(str(release))
        if found is None:
            raise ValueError("release desconocida; haz una búsqueda primero")
        return found

    # -- language -------------------------------------------------------
    def validate_language(self, release: dict | str, wanted: str) -> dict:
        rel = self._resolve(release)
        wanted_clean = normalize_language(wanted)
        guess = rel.get("language_guess") or "desconocido"
        if wanted_clean == "desconocido":
            return {"ok": True, "verdict": f"idioma no especificado; la release parece {guess}"}
        if guess == wanted_clean:
            return {"ok": True, "verdict": f"idioma compatible ({wanted_clean})"}
        if guess == "desconocido":
            return {
                "ok": False,
                "needs_confirmation": True,
                "verdict": f"el título no indica idioma; confirma con el usuario antes de descargar (pediste {wanted_clean})",
            }
        return {"ok": False, "verdict": f"release en {guess}, pero pediste {wanted_clean}: descarga bloqueada"}

    # -- downloads ------------------------------------------------------
    def add(self, release: dict | str, target_dir: str | None = None, category: str = CATEGORY) -> dict:
        rel = self._resolve(release)
        savepath = target_dir or f"{self.downloads_root.as_posix().rstrip('/')}/{category}"
        self._ensure_category(category)
        data = {"savepath": savepath, "category": category, "paused": "false", "autoTMM": "false"}
        magnet = self._magnet(rel)
        torrent = None if magnet else self._fetch_torrent(rel)
        if torrent:
            response = self._qbit(
                "POST",
                "/api/v2/torrents/add",
                data=data,
                files={"torrents": (torrent[0], torrent[1], "application/x-bittorrent")},
            )
        else:
            link = (
                magnet
                or self._remote_download_url(rel.get("magnet_url") or "")
                or self._remote_download_url(rel.get("download_url") or "")
            )
            if not link:
                raise ValueError("la release no tiene magnet ni download URL")
            response = self._qbit("POST", "/api/v2/torrents/add", data={**data, "urls": link})
        body = (response.text or "").strip()
        if response.status_code >= 400 or body.lower().startswith("fail"):
            raise RuntimeError(f"qBittorrent rechazó el torrent: {body[:200] or response.status_code}")
        return {
            "queued": True,
            "name": rel["title"],
            "guid": rel["guid"],
            "savepath": savepath,
            "category": category,
        }

    def download_media(self, guid: str, target: str, language: str | None = None) -> dict:
        target_key = (target or "").strip().lower()
        if target_key not in TARGETS:
            raise ValueError(f"destino desconocido: {target}; válidos: {', '.join(TARGETS)}")
        category_key, target_language = TARGETS[target_key]
        wanted = normalize_language(language) if language else (target_language or "desconocido")
        if target_language and language and normalize_language(language) != target_language:
            raise ValueError(f"el destino {target_key} es para idioma {target_language}, no {language}")
        release = self._resolve(guid)
        verdict = self.validate_language(release, wanted) if wanted != "desconocido" else {"ok": True, "verdict": ""}
        if not verdict["ok"]:
            return {"downloaded": False, **verdict}
        category = f"{category_key}-agent"
        savepath = f"{self.downloads_root.as_posix().rstrip('/')}/{category}"
        result = self.add(release, target_dir=savepath, category=category)
        result.update({"target": target_key, "language_verdict": verdict["verdict"]})
        if target_key in BOOK_TARGETS:
            result["library_target"] = str(self.books_root / target_key)
            result["note"] = "usa organize_downloads cuando termine para moverlo a la biblioteca"
        else:
            result["download_path"] = savepath
            result["note"] = "películas, series, anime y música no se mueven a la biblioteca; quedan en download_path"
        return result

    def download_book(self, guid: str, language: str) -> dict:
        target = {"es": "libros_es", "en": "english", "ro": "rumano"}.get(normalize_language(language))
        if target is None:
            raise ValueError("indica el idioma del libro: es, en o ro")
        return self.download_media(guid, target, language=language)

    def _ensure_category(self, category: str) -> None:
        try:
            response = self._qbit("POST", "/api/v2/torrents/createCategory", data={"category": category})
        except httpx.HTTPError:
            return
        if response.status_code >= 500:
            raise RuntimeError(f"no se pudo crear la categoría {category} en qBittorrent")

    @staticmethod
    def _magnet(rel: dict) -> str:
        for candidate in (rel.get("magnet_url"), rel.get("guid")):
            if isinstance(candidate, str) and candidate.startswith("magnet:"):
                return candidate
        return ""

    def _fetch_torrent(self, rel: dict) -> tuple[str, bytes] | None:
        if self._magnet(rel):
            return None
        url = rel.get("download_url") or rel.get("magnet_url")
        if not url:
            return None
        try:
            response = self._http.get(url, headers={"X-Api-Key": self.api_key})
            response.raise_for_status()
        except httpx.HTTPError:
            return None
        content = response.content
        if not content or len(content) > 20_000_000 or not content.startswith(b"d"):
            return None
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", rel.get("title") or "release")[:120] or "release"
        return f"{safe}.torrent", content

    def _remote_download_url(self, url: str) -> str:
        if not url:
            return ""
        parsed = urllib.parse.urlsplit(url)
        if parsed.hostname in ("127.0.0.1", "localhost"):
            base = urllib.parse.urlsplit(self.prowlarr_url)
            return urllib.parse.urlunsplit((parsed.scheme or base.scheme, base.netloc, parsed.path, parsed.query, ""))
        return url

    def _qbit(self, method: str, path: str, **kwargs) -> httpx.Response:
        url = f"{self.qbit_url}{path}"
        response = self._http.request(method, url, **kwargs)
        if response.status_code in (401, 403) and self._qbit_login():
            response = self._http.request(method, url, **kwargs)
        return response

    def _qbit_login(self) -> bool:
        username = os.environ.get("QBIT_USERNAME", "")
        password = os.environ.get("QBIT_PASSWORD")
        if not username or password is None:
            return False
        response = self._http.post(
            f"{self.qbit_url}/api/v2/auth/login",
            data={"username": username, "password": password},
        )
        return response.status_code == 200 and (response.text or "").strip().lower() == "ok."

    def queue(self, category: str | None = None) -> list[dict]:
        category_key = normalize_category(category) if category else None
        qbit_category = f"{category_key}-agent" if category_key else None
        params = {"category": qbit_category} if qbit_category else {}
        response = self._qbit("GET", "/api/v2/torrents/info", params=params)
        response.raise_for_status()
        rows = []
        for item in response.json() or []:
            item_category = item.get("category") or ""
            if qbit_category is None and item_category not in AGENT_CATEGORIES:
                continue
            rows.append(
                {
                    "name": item.get("name") or "",
                    "category": item_category,
                    "progress": round(float(item.get("progress") or 0) * 100, 1),
                    "state": item.get("state") or "",
                    "size_gb": round(float(item.get("size") or 0) / 1_000_000_000, 2),
                }
            )
        return rows

    # -- library --------------------------------------------------------
    def organize(
        self,
        completed_name: str,
        language: str | None = "desconocido",
        target: str | None = None,
        category: str | None = None,
    ) -> dict:
        category_key = normalize_category(category) if category else None
        if target:
            target_key = target.strip().lower()
            if target_key not in TARGETS:
                raise ValueError(f"destino desconocido: {target}")
            if target_key in VIDEO_TARGETS:
                source = self._find_download(completed_name, [TARGETS[target_key][0]])
                return {
                    "moved": [],
                    "skipped": [],
                    "download_path": str(source),
                    "note": "películas, series, anime y música no se mueven a la biblioteca",
                }
            category_key, _ = TARGETS[target_key]
        source = self._find_download(
            completed_name, [category_key] if category_key else ["books", "comics", "manga"]
        )
        if not source.is_dir():
            raise ValueError(f"no existe la carpeta de descarga: {completed_name}")
        language_clean = normalize_language(language)
        moved: list[str] = []
        skipped: list[str] = []
        targets: set[str] = set()
        for path in sorted(source.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in EBOOK_EXTS:
                skipped.append(path.name)
                continue
            if target:
                folder = target_key
            elif path.suffix.lower() in COMIC_EXTS:
                folder = "manga_es" if _MANGA.search(f"{source.name} {path.relative_to(source)}") else "comics_es"
            else:
                folder = LANGUAGE_DIRS.get(language_clean, "libros")
            destination_dir = self.books_root / folder
            destination_dir.mkdir(parents=True, exist_ok=True)
            destination = _unique(destination_dir / path.name)
            shutil.move(str(path), str(destination))
            moved.append(str(destination.relative_to(self.books_root)))
            targets.add(folder)
        return {
            "moved": moved,
            "skipped": skipped,
            "target_dirs": sorted(targets),
            "source": str(source.relative_to(self.downloads_root)),
        }

    def _find_download(self, completed_name: str, categories: list[str]) -> Path:
        for name in categories:
            candidate = _safe_child(self.downloads_root / f"{name}-agent", completed_name)
            if candidate.exists():
                return candidate
        return _safe_child(self.downloads_root / f"{categories[0]}-agent", completed_name)
