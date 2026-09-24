import pytest

from ttt.torrent.fetch import _assert_public
from ttt.torrent.validate import InvalidTorrent


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/x.torrent",
    "http://localhost/x.torrent",
    "http://10.0.0.5/x.torrent",
    "http://192.168.1.1/x.torrent",
    "http://169.254.169.254/latest/meta-data",
    "http://[::1]/x.torrent",
    "ftp://example.com/x.torrent",
    "file:///etc/passwd",
])
async def test_private_and_non_http_urls_are_refused(url):
    with pytest.raises(InvalidTorrent) as exc:
        await _assert_public(url)
    assert exc.value.code == "err_bad_url"


async def test_unresolvable_host_is_reported_as_unreachable():
    # .invalid never resolves (RFC 2606), with or without network access
    with pytest.raises(InvalidTorrent) as exc:
        await _assert_public("https://no-such-host.invalid/x.torrent")
    assert exc.value.code == "err_unreachable"


async def test_connection_failure_is_reported_as_unreachable(monkeypatch):
    import httpx

    from ttt.torrent import fetch

    async def public(url):
        return None

    def refuse(request):
        raise httpx.ConnectError("connection refused", request=request)

    monkeypatch.setattr(fetch, "_assert_public", public)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(fetch.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(refuse), **kw))
    with pytest.raises(InvalidTorrent) as exc:
        await fetch.fetch_torrent("https://example.com/x.torrent", 1024)
    assert exc.value.code == "err_unreachable"


async def test_http_error_status_is_a_fetch_error(monkeypatch):
    import httpx

    from ttt.torrent import fetch

    async def public(url):
        return None

    monkeypatch.setattr(fetch, "_assert_public", public)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(fetch.httpx, "AsyncClient", lambda **kw: real_client(
        transport=httpx.MockTransport(lambda r: httpx.Response(404)), **kw))
    with pytest.raises(InvalidTorrent) as exc:
        await fetch.fetch_torrent("https://example.com/x.torrent", 1024)
    assert exc.value.code == "err_url_fetch"
