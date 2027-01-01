"""API endpoint tests with mocked lookups."""


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_invalid_isbn(client):
    r = client.get("/api/v1/books/123")
    assert r.status_code == 400
    assert "not a valid ISBN" in r.json()["detail"]


def test_isbnlib_hit(client, monkeypatch):
    async def fake_lookup(isbn, timeout):
        return {
            "isbn": isbn,
            "title": "The Pragmatic Programmer",
            "authors": ["Andrew Hunt", "David Thomas"],
            "publisher": "Addison-Wesley",
            "year": 1999,
            "language": "en",
            "source": "isbnlib",
        }

    monkeypatch.setattr("app.isbn_lookup.lookup", fake_lookup)
    r = client.get("/api/v1/books/978-0201616224")
    assert r.status_code == 200
    data = r.json()
    assert data["source"] == "isbnlib"
    assert data["title"] == "The Pragmatic Programmer"
    assert data["authors"] == ["Andrew Hunt", "David Thomas"]


def test_llm_fallback(client, monkeypatch):
    async def miss(isbn, timeout):
        return None

    async def llm_hit(isbn, settings):
        return {
            "isbn": isbn,
            "title": "Неизвестная книга",
            "authors": ["Иван Иванов"],
            "publisher": None,
            "year": 2020,
            "description": None,
            "cover_url": None,
            "language": "ru",
            "source": "llm",
        }

    monkeypatch.setattr("app.isbn_lookup.lookup", miss)
    monkeypatch.setattr("app.llm_lookup.lookup", llm_hit)
    r = client.get("/api/v1/books/9783160158432")
    assert r.status_code == 200
    data = r.json()
    assert data["source"] == "llm"
    assert data["title"] == "Неизвестная книга"


def test_not_found(client, monkeypatch):
    async def miss(isbn, timeout):
        return None

    async def llm_miss(isbn, settings):
        return None

    monkeypatch.setattr("app.isbn_lookup.lookup", miss)
    monkeypatch.setattr("app.llm_lookup.lookup", llm_miss)
    r = client.get("/api/v1/books/9783160158432")
    assert r.status_code == 404


def test_llm_failure_returns_502(client, monkeypatch):
    async def miss(isbn, timeout):
        return None

    async def llm_fail(isbn, settings):
        raise LookupError("boom")

    monkeypatch.setattr("app.isbn_lookup.lookup", miss)
    monkeypatch.setattr("app.llm_lookup.lookup", llm_fail)
    r = client.get("/api/v1/books/9783160158432")
    assert r.status_code == 502


def test_cache_used_on_second_request(client, monkeypatch):
    calls = {"n": 0}

    async def fake_lookup(isbn, timeout):
        calls["n"] += 1
        return {
            "isbn": isbn,
            "title": "Cached Book",
            "authors": [],
            "publisher": None,
            "year": None,
            "language": None,
            "source": "isbnlib",
        }

    monkeypatch.setattr("app.isbn_lookup.lookup", fake_lookup)
    for _ in range(2):
        r = client.get("/api/v1/books/9780306406157")
        assert r.status_code == 200
    assert calls["n"] == 1