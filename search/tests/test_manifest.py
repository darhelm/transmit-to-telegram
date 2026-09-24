import hashlib
import json

from ttt_search.manifest import load_manifest


def write(tmp_path, entries, files):
    for name, body in files.items():
        (tmp_path / name).write_text(body)
    (tmp_path / "manifest.json").write_text(json.dumps({"plugins": entries}))


def entry(file, body, **over):
    base = {"id": file[:-3], "file": file, "name": file, "site": "https://s.example",
            "source": "https://raw.example/" + file,
            "sha256": hashlib.sha256(body.encode()).hexdigest(),
            "categories": ["all"], "adult": False, "download_torrent": False,
            "test_query": "2024"}
    base.update(over)
    return base


def test_loads_matching_plugins(tmp_path):
    write(tmp_path, [entry("a.py", "x = 1")], {"a.py": "x = 1"})
    (plugin,) = load_manifest(tmp_path)
    assert (plugin.id, plugin.categories, plugin.adult) == ("a", ("all",), False)


def test_refuses_tampered_or_missing_files(tmp_path):
    write(tmp_path, [entry("a.py", "x = 1"), entry("b.py", "y = 2")],
          {"a.py": "x = 1  # tampered"})
    assert load_manifest(tmp_path) == []


def test_rejects_path_tricks(tmp_path):
    write(tmp_path, [entry("../evil.py", "x"), entry("a.py", "x", id="../a")], {"a.py": "x"})
    assert load_manifest(tmp_path) == []
