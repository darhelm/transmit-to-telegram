"""Static (AST) safety scan of a qBittorrent search plugin. Never executes the plugin."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

BLOCKED_CALLS = {"eval", "exec", "compile", "__import__"}
BLOCKED_ATTR_CALLS = {
    ("os", "system"), ("os", "popen"), ("pickle", "load"), ("pickle", "loads"),
    ("marshal", "load"), ("marshal", "loads"),
}
BLOCKED_MODULES = {"subprocess", "ctypes", "pickle", "marshal", "multiprocessing", "pty"}
STDLIB_OK = {
    "novaprinter", "helpers", "re", "json", "html", "urllib", "http", "datetime", "time",
    "math", "xml", "gzip", "io", "collections", "functools", "itertools", "string", "typing",
    "enum", "dataclasses", "concurrent", "threading", "logging", "ssl", "zlib", "random",
    "hashlib", "calendar", "locale", "unicodedata", "codecs", "email", "base64", "os", "sys",
    "tempfile", "pathlib", "socket", "struct", "decimal", "__future__", "abc", "contextlib",
    "operator", "copy", "traceback", "configparser", "importlib", "timeit", "difflib",
    "binascii", "urllib3", "warnings", "textwrap", "numbers", "fractions", "heapq", "bisect",
}


@dataclass
class ScanReport:
    hard: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)
    download_torrent: bool = False
    categories: list[str] = field(default_factory=list)
    site: str = ""


def _assigns(stmt: ast.stmt, name: str) -> bool:
    return isinstance(stmt, ast.Assign) and any(getattr(t, "id", "") == name
                                                for t in stmt.targets)


def _plugin_class(node: ast.ClassDef) -> bool:
    """A search() method and a class-level url (name may be set in __init__)."""
    methods = {s.name for s in node.body if isinstance(s, ast.FunctionDef)}
    return "search" in methods and any(_assigns(s, "url") for s in node.body)


def _category_keys(node: ast.ClassDef) -> list[str]:
    """supported_categories as a class attribute or as self.supported_categories = {...}."""
    for stmt in ast.walk(node):
        if not isinstance(stmt, ast.Assign) or not isinstance(stmt.value, ast.Dict):
            continue
        for target in stmt.targets:
            name = getattr(target, "id", None) or getattr(target, "attr", None)
            if name == "supported_categories":
                return [k.value for k in stmt.value.keys if isinstance(k, ast.Constant)]
    return []


# PEP 263 coding cookie, only valid on the first two lines
_COOKIE = re.compile(rb"^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")


def _encoding_problem(body: bytes) -> str | None:
    """Python honours a coding cookie at import time, so a file declaring e.g. UTF-7 would
    run different code than a UTF-8 reader (and this scan) sees. Only UTF-8 is allowed."""
    for line in body.splitlines()[:2]:
        match = _COOKIE.match(line)
        if match and match.group(1).decode().lower().replace("_", "-") not in ("utf-8", "utf8"):
            return f"declares a non-UTF-8 source encoding ({match.group(1).decode()})"
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        return "is not valid UTF-8"
    return None


def scan_source(source: str | bytes) -> ScanReport:
    report = ScanReport()
    if isinstance(source, bytes):
        problem = _encoding_problem(source)
        if problem:
            report.hard.append(problem)
            return report
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        report.hard.append(f"syntax error: {exc}")
        return report
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            modules = ([a.name for a in node.names] if isinstance(node, ast.Import)
                       else [node.module or ""])
            for module in modules:
                root = module.split(".")[0]
                if root in BLOCKED_MODULES and module != "multiprocessing.dummy":  # thread pool
                    report.hard.append(f"imports {module} (line {node.lineno})")
                elif root not in STDLIB_OK:
                    report.notes.append(f"imports {module} (line {node.lineno})")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in BLOCKED_CALLS:
                report.hard.append(f"calls {func.id}() (line {node.lineno})")
            elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                pair = (func.value.id, func.attr)
                if pair in BLOCKED_ATTR_CALLS or (func.value.id == "os" and func.attr.startswith(
                        ("exec", "spawn", "fork"))):
                    report.hard.append(f"calls {pair[0]}.{pair[1]}() (line {node.lineno})")
                elif func.attr in ("bind", "listen"):
                    report.hard.append(f"opens a listening socket (line {node.lineno})")
                elif func.attr in ("b64decode", "import_module"):
                    report.notes.append(f"calls {pair[0]}.{pair[1]}() (line {node.lineno})")
            elif isinstance(func, ast.Name) and func.id == "open" and len(node.args) > 1:
                mode = node.args[1]
                if isinstance(mode, ast.Constant) and "w" in str(mode.value):
                    report.notes.append(f"writes a file (line {node.lineno})")
        elif isinstance(node, ast.ClassDef) and _plugin_class(node):
            report.classes.append(node.name)
            report.categories = _category_keys(node)
            for stmt in node.body:
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "download_torrent":
                    report.download_torrent = True
                if _assigns(stmt, "url") and isinstance(stmt.value, ast.Constant) \
                        and isinstance(stmt.value.value, str):
                    report.site = stmt.value.value
    if len(report.classes) != 1:
        report.hard.append(f"expected exactly one plugin class, found {report.classes}")
    if not report.categories:
        report.categories = ["all"]
    return report
