"""Direct tests of the tree-sitter code outline: what it keeps, what it skips and the limits it respects."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from leanqa.analyzer import treesitter
from leanqa.analyzer.treesitter import outline


@pytest.fixture(scope="module")
def real_grammars(tmp_path_factory) -> None:
    """The real grammars are fetched on first use: machines that are offline skip the tests that need them."""
    root = tmp_path_factory.mktemp("probe")
    probe = root / "probe.py"
    probe.write_text("def probe():\n    return 1\n", encoding="utf-8")
    found = outline(root, [probe])
    if not found["available"] or not found["symbols"]:
        pytest.skip("tree-sitter grammars are not available here")


def put(root: Path, name: str, text: str) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def names(result: dict) -> list[str]:
    return [s["name"] for s in result["symbols"]]


def fake_pack(monkeypatch, *, detect, process):
    """A stand-in for the grammar package, so the control flow of ``outline`` can be driven exactly."""
    module = types.ModuleType("tree_sitter_language_pack")
    module.detect_language = detect
    module.process = process
    module.ProcessConfig = lambda language: language
    monkeypatch.setitem(sys.modules, "tree_sitter_language_pack", module)


def item(name, kind=None):
    return types.SimpleNamespace(name=name, kind=kind)


# --- without real grammars ---------------------------------------------------------------------------------------
def test_outline_reports_unavailable_when_the_grammar_package_cannot_be_imported(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "tree_sitter_language_pack", None)  # makes `import` raise ImportError
    source = put(tmp_path, "main.py", "def run():\n    pass\n")
    assert outline(tmp_path, [source]) == {"available": False, "files": 0, "symbols": []}


def test_outline_of_no_files_is_available_but_empty(tmp_path, monkeypatch):
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: None)
    assert outline(tmp_path, []) == {"available": True, "files": 0, "symbols": []}


def test_kind_is_the_last_dotted_part_in_lower_case_and_nameless_items_are_dropped(tmp_path, monkeypatch):
    structure = [item("Shop", "SymbolKind.Class"), item(None, "SymbolKind.Function"), item("", "Function"),
                 item("go", "Function")]
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: types.SimpleNamespace(structure=structure))
    source = put(tmp_path, "a.py", "x = 1\n")
    result = outline(tmp_path, [source])
    assert result["symbols"] == [
        {"name": "Shop", "kind": "class", "file": "a.py"},
        {"name": "go", "kind": "function", "file": "a.py"},
    ]


def test_item_without_a_kind_attribute_gets_an_empty_kind(tmp_path, monkeypatch):
    structure = [types.SimpleNamespace(name="thing")]
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: types.SimpleNamespace(structure=structure))
    source = put(tmp_path, "a.py", "x = 1\n")
    assert outline(tmp_path, [source])["symbols"] == [{"name": "thing", "kind": "", "file": "a.py"}]


def test_a_file_whose_language_is_not_detected_is_skipped_and_not_counted(tmp_path, monkeypatch):
    fake_pack(monkeypatch, detect=lambda p: None, process=lambda src, cfg: pytest.fail("must not be parsed"))
    source = put(tmp_path, "a.py", "x = 1\n")
    assert outline(tmp_path, [source]) == {"available": True, "files": 0, "symbols": []}


def test_a_parser_failure_skips_that_file_and_keeps_the_others(tmp_path, monkeypatch):
    def process(source, config):
        if "boom" in source:
            raise RuntimeError("grammar could not be loaded")
        return types.SimpleNamespace(structure=[item("ok", "Function")])

    fake_pack(monkeypatch, detect=lambda p: "python", process=process)
    bad = put(tmp_path, "bad.py", "boom\n")
    good = put(tmp_path, "good.py", "fine\n")
    result = outline(tmp_path, [bad, good])
    assert result == {"available": True, "files": 1, "symbols": [{"name": "ok", "kind": "function", "file": "good.py"}]}


def test_a_result_without_structure_counts_the_file_but_adds_no_symbols(tmp_path, monkeypatch):
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: types.SimpleNamespace(structure=None))
    source = put(tmp_path, "a.py", "x = 1\n")
    assert outline(tmp_path, [source]) == {"available": True, "files": 1, "symbols": []}


def test_at_most_25_symbols_are_taken_from_each_file(tmp_path, monkeypatch):
    structure = [item(f"f{i}", "Function") for i in range(40)]
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: types.SimpleNamespace(structure=structure))
    source = put(tmp_path, "a.py", "x = 1\n")
    result = outline(tmp_path, [source])
    assert names(result) == [f"f{i}" for i in range(25)]


def test_the_symbol_list_is_cut_at_600_over_all_files(tmp_path, monkeypatch):
    structure = [item(f"f{i}", "Function") for i in range(25)]
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: types.SimpleNamespace(structure=structure))
    files = [put(tmp_path, f"m{i}.py", "x = 1\n") for i in range(30)]
    result = outline(tmp_path, files)
    assert (result["files"], len(result["symbols"])) == (30, 600)


def test_only_the_first_max_files_sources_are_parsed(tmp_path, monkeypatch):
    monkeypatch.setattr(treesitter, "MAX_FILES", 2)
    parsed: list[str] = []

    def process(source, config):
        parsed.append(source)
        return types.SimpleNamespace(structure=[])

    fake_pack(monkeypatch, detect=lambda p: "python", process=process)
    files = [put(tmp_path, "a.py", "aaaa"), put(tmp_path, "b.py", "bb"), put(tmp_path, "c.py", "c")]
    result = outline(tmp_path, files)
    assert result["files"] == 2 and parsed == ["aaaa", "bb"]  # largest first among files at the same depth


def test_nothing_is_parsed_once_the_time_budget_is_used_up(tmp_path, monkeypatch):
    monkeypatch.setattr(treesitter, "TIME_BUDGET_S", -1.0)
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: pytest.fail("over the time budget"))
    source = put(tmp_path, "a.py", "x = 1\n")
    assert outline(tmp_path, [source]) == {"available": True, "files": 0, "symbols": []}


def test_shallow_files_come_before_deep_ones_and_big_before_small_at_the_same_depth(tmp_path, monkeypatch):
    def process(source, config):
        return types.SimpleNamespace(structure=[item(source.strip(), "Function")])

    fake_pack(monkeypatch, detect=lambda p: "python", process=process)
    files = [
        put(tmp_path, "deep/er/x.py", "deepest-but-huge" + " " * 500),
        put(tmp_path, "small.py", "small"),
        put(tmp_path, "pkg/mid.py", "middle"),
        put(tmp_path, "large.py", "large-file" + " " * 50),
    ]
    result = outline(tmp_path, files)
    assert [s["file"] for s in result["symbols"]] == ["large.py", "small.py", "pkg/mid.py", "deep/er/x.py"]


def test_markup_and_unknown_files_never_reach_the_parser(tmp_path, monkeypatch):
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: pytest.fail("not a source file"))
    files = [put(tmp_path, n, "x") for n in ("page.html", "style.css", "q.sql", "run.sh", "notes.txt", "LICENSE")]
    assert outline(tmp_path, files) == {"available": True, "files": 0, "symbols": []}


def test_a_listed_file_that_no_longer_exists_does_not_break_the_outline(tmp_path, monkeypatch):
    fake_pack(monkeypatch, detect=lambda p: "python", process=lambda src, cfg: types.SimpleNamespace(structure=[item("ok", "Function")]))
    kept = put(tmp_path, "kept.py", "x = 1\n")
    gone = tmp_path / "gone.py"  # listed, then deleted before the outline ran
    assert names(outline(tmp_path, [gone, kept])) == ["ok"]


# --- with the real grammars --------------------------------------------------------------------------------------
def test_python_classes_and_functions_are_listed_with_their_kinds(tmp_path, real_grammars):
    source = put(tmp_path, "shop.py", "class Shop:\n    def method(self):\n        pass\n\ndef checkout():\n    return 1\n")
    assert outline(tmp_path, [source]) == {"available": True, "files": 1, "symbols": [
        {"name": "Shop", "kind": "class", "file": "shop.py"},
        {"name": "checkout", "kind": "function", "file": "shop.py"},
    ]}


@pytest.mark.parametrize("filename, code, expected", [
    ("api.ts", "interface I { x: number }\nenum E { A }\nfunction f() {}\nclass K {}\n",
     [("I", "interface"), ("E", "enum"), ("f", "function"), ("K", "class")]),
    ("app.js", "function foo() {}\nclass Bar {}\n", [("foo", "function"), ("Bar", "class")]),
    ("main.go", "package main\nfunc Main() {}\n", [("Main", "function")]),
    ("lib.rs", "struct S;\nfn run() {}\nenum E { A }\n", [("S", "struct"), ("run", "function"), ("E", "enum")]),
    ("app.rb", "class A\n  def b; end\nend\nmodule M\nend\n", [("A", "class"), ("M", "module")]),
    ("J.java", "class J { void m() {} }\ninterface Q {}\n", [("J", "class"), ("Q", "interface")]),
    ("page.php", "<?php\nclass P { function f() {} }\nfunction g() {}\n", [("P", "class"), ("g", "function")]),
    ("C.cs", "class C { void M() {} }\n", [("C", "class")]),
])
def test_top_level_symbols_are_listed_for_each_supported_language(tmp_path, real_grammars, filename, code, expected):
    source = put(tmp_path, filename, code)
    result = outline(tmp_path, [source])
    assert result["files"] == 1
    assert [(s["name"], s["kind"]) for s in result["symbols"]] == expected


def test_an_empty_source_file_is_parsed_and_has_no_symbols(tmp_path, real_grammars):
    source = put(tmp_path, "empty.py", "")
    assert outline(tmp_path, [source]) == {"available": True, "files": 1, "symbols": []}


def test_malformed_source_does_not_raise_and_still_counts_as_parsed(tmp_path, real_grammars):
    source = put(tmp_path, "broken.py", "def (((:\n class\n")
    assert outline(tmp_path, [source]) == {"available": True, "files": 1, "symbols": []}


def test_symbol_files_are_relative_posix_paths(tmp_path, real_grammars):
    source = put(tmp_path, "pkg/sub/mod.py", "def inner():\n    pass\n")
    assert outline(tmp_path, [source])["symbols"] == [{"name": "inner", "kind": "function", "file": "pkg/sub/mod.py"}]


def test_a_source_file_with_invalid_utf8_bytes_is_still_outlined(tmp_path, real_grammars):
    path = tmp_path / "latin.py"
    path.write_bytes(b"# caf\xe9\ndef cafe():\n    pass\n")
    assert names(outline(tmp_path, [path])) == ["cafe"]


def test_an_upper_case_extension_is_recognised(tmp_path, real_grammars):
    source = put(tmp_path, "OLD.PY", "def legacy():\n    pass\n")
    assert names(outline(tmp_path, [source])) == ["legacy"]
