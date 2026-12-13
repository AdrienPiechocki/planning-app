"""Les pages principales de l'interface web s'affichent."""
import pytest


@pytest.mark.parametrize("path", ["/semaine", "/media", "/skills", "/constraints", "/projets", "/sorties", "/import"])
def test_page_renders(client, path):
    response = client.get(path)
    assert response.status_code == 200
    assert "· Planning</title>" in response.text
