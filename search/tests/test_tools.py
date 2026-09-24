import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tools"))

import scan  # noqa: E402
import update_plugins  # noqa: E402

GOOD = '''
from helpers import retrieve_url
from novaprinter import prettyPrinter

class nyaasi(object):
    url = "https://nyaa.si"
    name = "Nyaa.si"
    supported_categories = {"all": "0_0", "anime": "1_0"}

    def search(self, what, cat="all"):
        prettyPrinter({})
'''


def test_scan_reads_metadata():
    report = scan.scan_source(GOOD)
    assert report.hard == [] and report.classes == ["nyaasi"]
    assert report.categories == ["all", "anime"] and report.site == "https://nyaa.si"
    assert report.download_torrent is False


def test_scan_blocks_dangerous_calls():
    for bad in ["import subprocess\n", "eval('1')\n", "import os\nos.system('x')\n",
                "exec(compile('1','x','exec'))\n", "import pickle\npickle.loads(b'')\n",
                "__import__('os')\n", "import ctypes\n"]:
        assert scan.scan_source(GOOD + bad).hard, bad


def test_scan_notes_are_not_blocking():
    report = scan.scan_source(GOOD + "import requests\nopen('c.json', 'w')\n")
    assert report.hard == [] and report.notes


def test_scan_rejects_unparsable():
    assert scan.scan_source("def (:\n").hard


WIKI = """
== Plugins for Public Sites ==
{|class="sortable"
|-
| [https://nyaa.si/ Nyaa.si]
| [https://github.com/a a]
| 1.0
| 4/Aug<br>2026
| [https://raw.githubusercontent.com/a/p/main/nyaasi.py [[x]]]
| ✔
|-
| [https://nyaa.si/ Nyaa.si]
| [https://github.com/b b]
| 2.0
| 1/Jan<br>2024
| [https://raw.githubusercontent.com/b/p/main/nyaa.py [[x]]]
| ✔
|}
== Plugins for Private Sites ==
{|
|-
| [https://priv.example/ Priv]
| [https://github.com/c c]
| 1
| 1/Jan<br>2026
| [https://raw.githubusercontent.com/c/p/main/priv.py [[x]]]
| ✔
|}
"""


def test_parse_wiki_sections_and_dates():
    rows = update_plugins.parse_wiki(WIKI)
    public = [r for r in rows if r.section == "Plugins for Public Sites"]
    assert [r.source_url.rsplit("/", 1)[1] for r in public] == ["nyaasi.py", "nyaa.py"]
    assert public[0].updated == date(2026, 8, 4)


def test_pick_newest_per_site():
    rows = [r for r in update_plugins.parse_wiki(WIKI)
            if r.section.startswith("Plugins for Public")]
    hosts = {r.source_url: "nyaa.si" for r in rows}
    (chosen,) = update_plugins.pick_per_site(rows, hosts)
    assert chosen.source_url.endswith("nyaasi.py")


INIT_STYLE = '''
class tokyotoshokan(object):
    url = 'http://tokyotosho.info'

    def __init__(self):
        self.name = 'Tokyo Toshokan'
        self.supported_categories = {'all': '0', 'anime': '1', 'games': '14'}

    def search(self, query, cat='all'):
        pass
'''


def test_scan_accepts_name_and_categories_set_in_init():
    report = scan.scan_source(INIT_STYLE)
    assert report.hard == [] and report.classes == ["tokyotoshokan"]
    assert report.categories == ["all", "anime", "games"]
    assert report.site == "http://tokyotosho.info"


def test_parse_wiki_name_ignores_favicon_link():
    wiki = ("== Plugins for Public Sites ==\n{|\n|-\n"
            "| [[https://www.google.com/s2/favicons?domain=zooqle.skin#.png]] "
            "[https://zooqle.skin/ Zooqle]\n| [https://github.com/a a]\n| 1\n| 1/Jan<br>2026\n"
            "| [https://raw.githubusercontent.com/a/p/main/zooqle.py [[x]]]\n| ✔\n|}\n")
    (row,) = update_plugins.parse_wiki(wiki)
    assert row.name == "Zooqle"


def test_scan_blocks_non_utf8_coding_cookies():
    hidden = b"# -*- coding: utf-7 -*-\n# +AAo-import subprocess+AAo-\n" + GOOD.encode()
    assert scan.scan_source(hidden).hard
    assert scan.scan_source(b"\xff\xfe junk" + GOOD.encode()).hard


def test_scan_accepts_utf8_cookie():
    assert scan.scan_source(b"# -*- coding: utf-8 -*-\n" + GOOD.encode()).hard == []


def test_diff_output_is_made_safe_for_the_terminal():
    shown = update_plugins.safe_line("ok\x1b[2K\rhidden\x07")
    assert "\x1b" not in shown and "\r" not in shown and "\x07" not in shown
