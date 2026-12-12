"""Requête envoyée à Ollama et lecture de sa réponse."""
import httpx
import pytest

from app.services import ai

# Référence prise à l'import, avant que la fixture `no_ollama` ne remplace la fonction
real_call_ollama = ai.call_ollama


def test_request_uses_a_json_schema(monkeypatch):
    sent = {}

    def post(url, json, timeout):
        sent.update(json)
        return httpx.Response(200, json={"message": {"content": "{}"}}, request=httpx.Request("POST", url))

    monkeypatch.setattr(ai.httpx, "post", post)
    real_call_ollama("système", "utilisateur")

    assert sent["format"] == ai.PROJECT_SCHEMA
    assert sent["think"] is False
    assert sent["options"]["temperature"] == 0.7


@pytest.mark.parametrize("raw", ["pas du JSON", '{"titre": "coupé', "[]", '{"description": "sans titre"}'])
def test_unusable_answers_are_rejected(raw):
    with pytest.raises(ai.OllamaError):
        ai.parse_project(raw)


def test_writer_model_only_applies_to_writing(monkeypatch):
    monkeypatch.setattr(ai.settings, "ollama_model", "lecteur")
    monkeypatch.setattr(ai.settings, "ollama_writer_model", "redacteur")
    with ai.writing():
        assert ai.current_model() == "redacteur"
    assert ai.current_model() == "lecteur"

    monkeypatch.setattr(ai.settings, "ollama_writer_model", "")
    with ai.writing():
        assert ai.current_model() == "lecteur"
