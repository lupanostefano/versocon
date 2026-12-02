"""Desktop settings survive separate processes and accept only known fields."""
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app.main import app
from app.preferences import Preferences, read_preferences, write_preferences


def test_preferenze_parziali_concorrenti(tmp_path):
    path = tmp_path / "prefs.sqlite3"
    assert read_preferences(path).model_dump(exclude_none=True) == {}
    assert not path.exists()
    changes = [Preferences(language="de"), Preferences(theme="manga"), Preferences(update_check=False)]
    with ThreadPoolExecutor() as pool:
        list(pool.map(lambda change: write_preferences(path, change), changes))
    assert read_preferences(path).model_dump(exclude_none=True) == {
        "language": "de", "theme": "manga", "update_check": False,
    }


def test_api_preferenze_convalida_origine_e_valori(monkeypatch, tmp_path):
    path = tmp_path / "prefs.sqlite3"
    monkeypatch.setattr(app.state, "preferences_path", path, raising=False)
    client = TestClient(app)
    url = "/api/preferences"
    assert client.get(url).json() == {}
    assert client.post(url, json={"theme": "manga"}).status_code == 403
    headers = {"X-VersoCon-Preferences": "desktop"}
    assert client.post(url, headers={**headers, "Origin": "https://example.com"}, json={"theme": "manga"}).status_code == 403
    for data in ({"update_check": "true"}, {"theme": "invalid"}, {"unknown": True}):
        assert client.post(url, headers=headers, json=data).status_code == 422
    assert not path.exists()

    values = {"onboarded": True, "language": "it", "theme": "manga", "update_check": False}
    assert client.post(url, headers=headers, json=values).status_code == 204
    assert client.get(url).json() == values
