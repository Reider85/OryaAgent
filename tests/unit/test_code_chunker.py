"""Tests for the tree-sitter code chunker (P-03)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from langchain_core.tools import ToolException

from app.core.cache import MemoryCache, set_cache
from app.core.config import clear_settings_cache
from app.core.security import UNTRUSTED_CONTENT_END, UNTRUSTED_CONTENT_START
from app.tools.code_chunker import (
    CODE_CHUNKER_DISABLED_MESSAGE,
    chunk_code,
    chunk_file,
    code_chunker,
)


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    set_cache(MemoryCache())
    yield
    set_cache(None)
    clear_settings_cache()


PYTHON_SOURCE = """\
import os

class UserService:
    def get_user(self, uid):
        return uid

def build_user(name):
    return name

X = 3
"""


def test_chunk_code_python_symbols_and_metadata():
    chunks = chunk_code(PYTHON_SOURCE, path="src/service.py")
    assert [chunk.symbol_name for chunk in chunks] == [
        "<statement:1>",
        "UserService",
        "UserService::get_user",
        "build_user",
        "<statement:10>",
    ]
    service = chunks[1]
    assert service.symbol_type == "class"
    assert (service.start_line, service.end_line) == (3, 5)
    assert service.language == "python"
    assert service.path == "src/service.py"
    assert "class UserService" in service.content
    assert service.external_ref == "src/service.py::UserService"


@pytest.mark.parametrize(
    ("language", "suffix", "source", "expected_type"),
    [
        ("javascript", "js", "class Foo {}\nfunction bar() {}\n", "class"),
        (
            "typescript",
            "ts",
            "interface Foo { a: number }\nclass Bar {}\n",
            "interface",
        ),
        ("go", "go", "package main\ntype Foo struct{}\nfunc Bar() {}\n", "type"),
        ("rust", "rs", "struct Foo { a: i32 }\nfn bar() {}\n", "struct"),
    ],
)
def test_chunk_code_supported_languages(language, suffix, source, expected_type):
    chunks = chunk_code(source, path=f"sample.{suffix}")
    assert chunks
    assert chunks[0].language == language
    assert chunks[0].symbol_type == expected_type
    assert all(chunk.start_line >= 1 for chunk in chunks)
    assert all(chunk.end_line >= chunk.start_line for chunk in chunks)


def test_chunk_code_unsupported_language_returns_empty():
    assert chunk_code("hello", path="notes.md") == []


def test_chunk_code_unique_external_refs_for_duplicate_names():
    source = "def dup():\n    pass\n\ndef dup():\n    return 1\n"
    chunks = chunk_code(source, path="a.py")
    assert len(chunks) == 2
    assert chunks[0].external_ref != chunks[1].external_ref


def test_chunk_file_reads_from_disk(tmp_path: Path):
    path = tmp_path / "module.py"
    path.write_text("def hello():\n    return 42\n", encoding="utf-8")
    chunks = chunk_file(path)
    assert len(chunks) == 1
    assert chunks[0].symbol_name == "hello"
    assert chunks[0].start_line == 1


async def test_code_chunker_tool_returns_framed_json(tmp_path: Path):
    path = tmp_path / "module.py"
    path.write_text("class A:\n    def b(self):\n        pass\n", encoding="utf-8")
    result = await code_chunker.ainvoke({"path": str(path)})
    assert isinstance(result, str)
    assert UNTRUSTED_CONTENT_START in result
    payload = json.loads(
        result.split(UNTRUSTED_CONTENT_START)[1].split(UNTRUSTED_CONTENT_END)[0].strip()
    )
    assert {item["symbol_name"] for item in payload} >= {"A", "A::b"}
    assert all("start_line" in item and "end_line" in item for item in payload)


async def test_code_chunker_tool_degrades_when_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    path = tmp_path / "module.py"
    path.write_text("class A: pass\n", encoding="utf-8")
    monkeypatch.setenv("ORYA_CODE_CHUNKER_ENABLED", "false")
    clear_settings_cache()
    result = await code_chunker.ainvoke({"path": str(path)})
    assert result == CODE_CHUNKER_DISABLED_MESSAGE


async def test_code_chunker_tool_rejects_missing_path(tmp_path: Path):
    with pytest.raises(ToolException):
        await code_chunker.ainvoke({"path": str(tmp_path / "missing.py")})
