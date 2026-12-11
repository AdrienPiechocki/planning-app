"""
Durée d'une vidéo distante, sans la télécharger.

MediaInfo n'a besoin que des en-têtes (parfois placés en fin de fichier) : on les
lui donne par morceaux, avec des requêtes HTTP « Range ».

La taille annoncée par Nextcloud dans la liste d'un dossier n'est pas fiable :
elle peut valoir 0 tant que le fichier n'a jamais été lu (stockage externe, par
exemple). La réponse à une lecture partielle donne alors la vraie taille.
"""
import io

import httpx
from pymediainfo import MediaInfo

CHUNK = 256 * 1024
MAX_DOWNLOAD = 24 * 1024 * 1024  # au-delà, on renonce pour ce fichier


class _RemoteFile(io.RawIOBase):
    """Un fichier distant que l'on peut lire et parcourir."""

    def __init__(self, client: httpx.Client, url: str, size: int):
        self._client, self._url, self._size = client, url, size
        self._position = 0
        self._chunks: dict[int, bytes] = {}
        if size <= 0:
            self._size = 0  # inconnue : la première lecture la donnera
            self._chunk(0)

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._position

    def seek(self, offset, whence=io.SEEK_SET):
        start = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}[whence]
        self._position = max(0, start + offset)
        return self._position

    def _chunk(self, index: int) -> bytes:
        if index not in self._chunks:
            if len(self._chunks) * CHUNK >= MAX_DOWNLOAD:
                raise OSError("durée introuvable dans les en-têtes")
            first = index * CHUNK
            last = (min(first + CHUNK, self._size) if self._size else first + CHUNK) - 1
            # Lecture en flux : un serveur qui ignore « Range » ne doit pas envoyer tout le film.
            with self._client.stream("GET", self._url, headers={"Range": f"bytes={first}-{last}"}) as response:
                if response.status_code != 206:
                    raise OSError(f"lecture partielle refusée (HTTP {response.status_code})")
                if not self._size:  # "bytes 0-262143/418249517"
                    self._size = int(response.headers.get("content-range", "").rpartition("/")[2])
                self._chunks[index] = response.read()
        return self._chunks[index]

    def read(self, size=-1):
        end = self._size if size is None or size < 0 else min(self._position + size, self._size)
        parts = []
        while self._position < end:
            index, offset = divmod(self._position, CHUNK)
            part = self._chunk(index)[offset:offset + end - self._position]
            if not part:
                break
            parts.append(part)
            self._position += len(part)
        return b"".join(parts)


def duration_minutes(client: httpx.Client, url: str, size: int) -> int | None:
    """La durée en minutes, ou None si elle ne peut pas être lue. `size` vaut 0 si elle est inconnue."""
    try:
        info = MediaInfo.parse(_RemoteFile(client, url, size), parse_speed=0)
        milliseconds = next((float(t.duration) for t in info.general_tracks if t.duration), 0)
    except (httpx.HTTPError, OSError, ValueError, RuntimeError):
        return None
    return max(1, round(milliseconds / 60_000)) if milliseconds else None
