import os
import zipfile

import pytest

from ttt.packager import (
    PackagingError,
    SourceFile,
    package,
    part_name,
    remove_tree,
    safe_base_name,
)
from ttt.storage import MODE_RAW, MODE_SPLIT, MODE_ZIP


def _files(tmp_path, sizes):
    src = tmp_path / "src"
    out = []
    for i, size in enumerate(sizes):
        path = src / "album" / f"track{i}.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(size))
        out.append(SourceFile(path, f"album/track{i}.bin"))
    return out


def _collect(tmp_path):
    """on_part callback that copies each part aside (the packager deletes it)."""
    got = []
    keep = tmp_path / "kept"
    keep.mkdir()

    def on_part(path, number, is_last):
        dest = keep / path.name
        dest.write_bytes(path.read_bytes())
        got.append((dest, number, is_last))

    return got, on_part


def test_raw_hands_over_the_file(tmp_path):
    files = _files(tmp_path, [100])
    got = []
    package(MODE_RAW, files, tmp_path / "out", "x", 10**6,
            lambda p, n, last: got.append((p, n, last)))
    assert got == [(files[0].path, 1, True)]
    assert files[0].path.exists()


def test_zip_single_file(tmp_path):
    files = _files(tmp_path, [1000, 2000])
    got, on_part = _collect(tmp_path)
    package(MODE_ZIP, files, tmp_path / "out", "My Album", 10**6, on_part)
    assert [(p.name, n, last) for p, n, last in got] == [("My Album.zip", 1, True)]
    with zipfile.ZipFile(got[0][0]) as zf:
        assert zf.namelist() == ["album/track0.bin", "album/track1.bin"]
        assert zf.read("album/track1.bin") == files[1].path.read_bytes()
    assert not any((tmp_path / "out").iterdir())  # parts removed after upload


def test_split_parts_join_back(tmp_path):
    files = _files(tmp_path, [50_000, 70_000, 30_000])
    got, on_part = _collect(tmp_path)
    package(MODE_SPLIT, files, tmp_path / "out", "album", 40_000, on_part, digits=2)
    names = [p.name for p, _, _ in got]
    assert names[0] == "album_part01.zip"
    assert [last for _, _, last in got] == [False] * (len(got) - 1) + [True]
    assert all(p.stat().st_size <= 40_000 for p, _, _ in got)
    assert all(p.stat().st_size == 40_000 for p, _, _ in got[:-1])

    joined = tmp_path / "joined.zip"
    with open(joined, "wb") as out:
        for part in sorted(p for p, _, _ in got):  # the same order `cat *_part*` uses
            out.write(part.read_bytes())
    with zipfile.ZipFile(joined) as zf:
        assert zf.testzip() is None
        for f in files:
            assert zf.read(f.arcname) == f.path.read_bytes()


def test_zip_mode_refuses_to_overflow(tmp_path):
    files = _files(tmp_path, [5000])
    with pytest.raises(PackagingError):
        package(MODE_ZIP, files, tmp_path / "out", "x", 1000, lambda *a: None)
    assert not any((tmp_path / "out").iterdir())


def test_stop_flag_aborts_and_cleans_up(tmp_path):
    files = _files(tmp_path, [3 * 1024 * 1024])
    with pytest.raises(PackagingError):
        package(MODE_SPLIT, files, tmp_path / "out", "x", 10**9, lambda *a: None,
                should_stop=lambda: True)
    assert not any((tmp_path / "out").iterdir())


def test_names():
    assert part_name("a", 3, 2) == "a_part03.zip"
    assert safe_base_name('bad/name:"x"?') == "bad_name_x"
    assert safe_base_name("...") == "download"
    assert len(safe_base_name("x" * 500)) == 80


def test_remove_tree_stays_inside_root(tmp_path):
    root = tmp_path / "root"
    (root / "job").mkdir(parents=True)
    (root / "job" / "f").write_text("x")
    outside = tmp_path / "keep"
    outside.mkdir()
    with pytest.raises(PackagingError):
        remove_tree(outside, root)
    with pytest.raises(PackagingError):
        remove_tree(root, root)
    (root / "link").symlink_to(outside)
    with pytest.raises(PackagingError):
        remove_tree(root / "link", root)  # resolves outside root
    remove_tree(root / "job", root)
    assert not (root / "job").exists() and outside.exists()
