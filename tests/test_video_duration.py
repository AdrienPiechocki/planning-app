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


def read(data, handle=None):
    sent = []

    def serve(request):
        first, last = map(int, request.headers["range"].removeprefix("bytes=").split("-"))
        sent.append(last - first + 1)
        return httpx.Response(206, content=data[first:last + 1])

    with httpx.Client(transport=httpx.MockTransport(handle or serve)) as client:
        return video_duration.duration_minutes(client, "https://cloud.test/film", len(data)), sum(sent)


def test_duration_is_read_without_downloading_the_file():
    data = media_file(minutes=42)
    minutes, downloaded = read(data)

    assert minutes == 42
    assert downloaded < len(data) / 10


@pytest.mark.parametrize("response", [httpx.Response(200, content=b"tout le fichier"), httpx.Response(403)])
def test_server_refusing_partial_reads(response):
    assert read(media_file(1), lambda _request: response)[0] is None


def test_not_a_video():
    assert read(b"du texte" * 100)[0] is None
