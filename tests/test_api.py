
from starlette.testclient import TestClient

import ctxlens.api as api
from ctxlens import repository


def make_client(monkeypatch, doc):
    identifier = str(doc["_id"])

    def fake_get(value):
        return doc if value in {identifier, doc["request_id"]} else None

    monkeypatch.setattr(repository, "get_document", fake_get)
    monkeypatch.setattr(
        repository,
        "recent",
        lambda *args, **kwargs: {
            "items": [repository.summarize(doc)],
            "window_minutes": 180,
            "scanned": 1,
            "truncated": False,
        },
    )
    monkeypatch.setattr(
        repository,
        "find_marker",
        lambda marker, since: {
            "marker": marker,
            "matches": [repository.summarize(doc)],
            "first": repository.summarize(doc),
            "latest": repository.summarize(doc),
            "window_minutes": 3,
        },
    )
    monkeypatch.setattr(repository, "cross_repeats", lambda *args, **kwargs: {"scanned": 0, "blocks": {}})
    return TestClient(api.app), identifier


def test_list_requests(monkeypatch, doc):
    client, identifier = make_client(monkeypatch, doc)
    response = client.get("/api/requests?limit=5")
    assert response.status_code == 200
    payload = response.json()
    assert payload["items"][0]["id"] == identifier


def test_request_detail_and_tree(monkeypatch, doc):
    client, identifier = make_client(monkeypatch, doc)
    response = client.get(f"/api/requests/{identifier}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["summary"]["id"] == identifier
    assert payload["root"]["children"]
    assert payload["analysis"]["totals"]["nodes"] > 10
    assert payload["analysis"]["stream"]["events"] == 4

    section = next(child for child in payload["root"]["children"] if child["kind"] == "section")
    children = client.get(f"/api/requests/{identifier}/nodes?parent={section['id']}").json()["children"]
    assert children
    message_id = children[0]["id"]
    node = client.get(f"/api/requests/{identifier}/node/{message_id}").json()["node"]
    assert node["id"] == message_id
    content = client.get(f"/api/requests/{identifier}/content/{message_id}").json()
    assert content["total"] > 0


def test_analysis_with_cross(monkeypatch, doc):
    client, identifier = make_client(monkeypatch, doc)
    response = client.get(f"/api/requests/{identifier}/analysis?cross=1")
    assert response.status_code == 200
    payload = response.json()
    assert "composition" in payload
    assert "cumulative" in payload


def test_report(monkeypatch, doc):
    client, identifier = make_client(monkeypatch, doc)
    response = client.get(f"/api/requests/{identifier}/report.md")
    assert response.status_code == 200
    assert response.text.startswith("# Context Lens report")


def test_find_marker(monkeypatch, doc):
    client, identifier = make_client(monkeypatch, doc)
    response = client.get("/api/find?marker=CTXLENS-TEST&since_minutes=3")
    assert response.status_code == 200
    assert response.json()["marker"] == "CTXLENS-TEST"


def test_missing_request(monkeypatch, doc):
    client, _identifier = make_client(monkeypatch, doc)
    assert client.get("/api/requests/000000000000000000000000").status_code == 404


def test_raw_and_static(monkeypatch, doc):
    client, identifier = make_client(monkeypatch, doc)
    raw = client.get(f"/api/requests/{identifier}/raw")
    assert raw.status_code == 200
    assert raw.json()["request_body"]["model"] == "test-model"
    index = client.get("/")
    assert index.status_code == 200
    assert "Context Lens" in index.text


def test_invalid_window_is_400(monkeypatch, doc):
    client, identifier = make_client(monkeypatch, doc)
    assert client.get(f"/api/requests/{identifier}/analysis?since_minutes=abc").status_code == 400
    assert client.get("/api/find?marker=x&since_minutes=abc").status_code == 400
