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
