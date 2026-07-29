async def test_ping(client):
    r = client.get("/api/v1/ping")
    assert r.status_code == 200, r.text
