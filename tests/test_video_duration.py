"""Lecture de la durée d'un fichier distant, par morceaux."""
import io
import wave

import httpx
import pytest

from app.services import video_duration


def media_file(minutes):
    """Un vrai fichier média (WAV, seul format que Python sait écrire) d'une durée donnée."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(1)
        audio.setframerate(8000)
        audio.writeframes(bytes(8000 * 60 * minutes))
    return buffer.getvalue()


def read(data, handle=None, listed_size=None):
    sent = []

    def serve(request):
        first, last = map(int, request.headers["range"].removeprefix("bytes=").split("-"))
        sent.append(last - first + 1)
        part = data[first:last + 1]
        content_range = f"bytes {first}-{first + len(part) - 1}/{len(data)}"
        return httpx.Response(206, content=part, headers={"Content-Range": content_range})

    with httpx.Client(transport=httpx.MockTransport(handle or serve)) as client:
        size = len(data) if listed_size is None else listed_size
        return video_duration.duration_minutes(client, "https://cloud.test/film", size), sum(sent)


def test_duration_is_read_without_downloading_the_file():
    data = media_file(minutes=42)
    minutes, downloaded = read(data)

    assert minutes == 42
    assert downloaded < len(data) / 10


def test_size_listed_as_zero_by_nextcloud():
    assert read(media_file(minutes=24), listed_size=0)[0] == 24


@pytest.mark.parametrize("response", [httpx.Response(200, content=b"tout le fichier"), httpx.Response(403)])
def test_server_refusing_partial_reads(response):
    assert read(media_file(1), lambda _request: response)[0] is None


def test_not_a_video():
    assert read(b"du texte" * 100)[0] is None
