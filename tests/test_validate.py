import base64

import pytest

from ttt.config import parse_extensions
from ttt.torrent.validate import (
    InvalidTorrent,
    TorrentFile,
    bdecode,
    check_contents,
    extract_link,
    parse_magnet,
    parse_torrent_bytes,
)

BLOCKED = parse_extensions("exe,bat,sh")
HASH = "c9e15763f722f23e98a29decdfae341b98d53056"


def test_torrent_bytes_info_hash_matches_sha1_of_info(make_torrent):
    data, expected = make_torrent()
    src = parse_torrent_bytes(data, 5_000_000)
    assert src.kind == "torrent"
    assert src.info_hash == expected


@pytest.mark.parametrize("data", [b"", b"hello", b"d4:spam4:eggse", b"i1e", b"d4:infoi1ee"])
def test_torrent_bytes_rejects_non_torrents(data):
    with pytest.raises(InvalidTorrent):
        parse_torrent_bytes(data, 5_000_000)


def test_torrent_bytes_size_limit(make_torrent):
    data, _ = make_torrent()
    with pytest.raises(InvalidTorrent) as exc:
        parse_torrent_bytes(data, len(data) - 1)
    assert exc.value.code == "err_torrent_too_big"


@pytest.mark.parametrize("data", [b"i01e", b"i-0e", b"5:abc", b"d1:ai1e", b"le" + b"x"])
def test_bdecode_rejects_malformed(data):
    with pytest.raises(InvalidTorrent):
        bdecode(data)


def test_bdecode_depth_limit():
    with pytest.raises(InvalidTorrent):
        bdecode(b"l" * 200 + b"e" * 200)


def test_magnet_hex_and_base32():
    assert parse_magnet(f"magnet:?xt=urn:btih:{HASH.upper()}&dn=x").info_hash == HASH
    b32 = base64.b32encode(bytes.fromhex(HASH)).decode()
    assert parse_magnet(f"magnet:?xt=urn:btih:{b32}").info_hash == HASH


def test_magnet_v2():
    digest = "ab" * 32
    assert parse_magnet(f"magnet:?xt=urn:btmh:1220{digest}").info_hash == digest


@pytest.mark.parametrize("uri", ["magnet:?dn=x", "magnet:?xt=urn:btih:zzz", "http://x"])
def test_magnet_rejects_bad(uri):
    with pytest.raises(InvalidTorrent):
        parse_magnet(uri)


def test_extract_link_prefers_magnet():
    text = f"see https://a.example/x.torrent and magnet:?xt=urn:btih:{HASH}"
    assert extract_link(text) == ("magnet", f"magnet:?xt=urn:btih:{HASH}")
    assert extract_link("get (https://a.example/x.torrent).") == (
        "url", "https://a.example/x.torrent")
    assert extract_link("hello") is None


def test_contents_ok():
    check_contents([TorrentFile("show/ep1.mkv", 10), TorrentFile("show/readme.txt", 1)], BLOCKED)


@pytest.mark.parametrize("path", [
    "show/setup.exe", "show/SETUP.EXE", "show/movie.mp4.exe", "evil.exe. ", "run.sh",
    "../escape.mkv", "/abs.mkv", "a//b.mkv",
])
def test_contents_rejects_dangerous(path):
    with pytest.raises(InvalidTorrent) as exc:
        check_contents([TorrentFile(path, 10)], BLOCKED)
    assert exc.value.code == "err_dangerous"


def test_contents_rejects_symlinks_and_empty():
    with pytest.raises(InvalidTorrent):
        check_contents([TorrentFile("a/link", 0, symlink=True)], BLOCKED)
    with pytest.raises(InvalidTorrent):
        check_contents([TorrentFile("a/.pad/1", 5, pad=True)], BLOCKED)


def test_pad_files_are_ignored():
    check_contents([TorrentFile("a/x.mkv", 5), TorrentFile(".pad/setup.exe", 5, pad=True)],
                   BLOCKED)
