"""P-24: AST-aware partial diff parser for streaming executor output."""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass

DEFAULT_MAX_DIFF_CHARS = 8000

EARLY_CHECKABLE_MARKERS = (
    "endpoint",
    "route",
    "url",
    "path",
    "exists",
    "exists at",
    "symbol",
    "function",
    "class",
    "file",
    "method",
    "signature",
    "эндпоинт",
    "существует",
    "файл",
    "функция",
    "класс",
    "метод",
    "сигнатура",
)


@dataclass(frozen=True)
class PartialDiff:
    """Immutable snapshot of one streamed diff candidate."""

    text: str
    code: str
    language: str
    sha256: str
    valid: bool
    closed: bool
    degraded: bool = False

    @property
    def malformed(self) -> bool:
        """A closed block that failed AST validation must not be tested."""
        return self.closed and not self.valid and not self.degraded

    @property
    def early_checkable(self) -> bool:
        """Only an AST-validated snapshot may trigger an early verdict."""
        return self.valid and not self.degraded


def _added_lines(text: str) -> str:
    """Reconstruct added code from a unified diff for AST validation."""
    lines = text.splitlines()
    if not any(line.startswith(("diff --git", "--- ", "@@")) for line in lines):
        return text
    added = [
        line[1:]
        for line in lines
        if line.startswith("+") and not line.startswith("+++")
    ]
    return "\n".join(added) if added else text


def _extract_block(text: str, max_chars: int) -> tuple[str, str, bool]:
    """Return (language, body, closed) for the last fenced code block."""
    found: tuple[str, str, bool] | None = None
    pos = 0
    while True:
        start = text.find("```", pos)
        if start < 0:
            break
        header_end = text.find("\n", start)
        if header_end < 0:
            break
        header = text[start + 3 : header_end].strip().lower()
        language = header.split()[0] if header else ""
        body_start = header_end + 1
        close = text.find("```", body_start)
        if close >= 0:
            found = (language, text[body_start:close], True)
            pos = close + 3
        else:
            found = (language, text[body_start:], False)
            break
    if found is None:
        return "", text[-max_chars:], False
    language, body, closed = found
    return language, body[-max_chars:], closed


def _ast_valid(code: str, language: str) -> tuple[bool, bool]:
    """Validate with an AST parser; degraded means no parser was available."""
    if language in ("", "python", "py", "python3", "diff", "patch"):
        try:
            ast.parse(code)
        except (SyntaxError, ValueError, MemoryError, RecursionError):
            return False, False
        return True, False
    try:
        from app.tools.code_chunker import chunk_code
    except ImportError:
        return False, True
    try:
        return bool(chunk_code(code, language=language)), False
    except Exception:
        return False, True


def parse_partial_diff(
    text: str, *, max_chars: int = DEFAULT_MAX_DIFF_CHARS
) -> PartialDiff | None:
    """Parse the latest candidate diff from a streamed executor response."""
    if not isinstance(text, str) or not text.strip():
        return None
    language, body, closed = _extract_block(text, max(256, max_chars))
    if not body.strip():
        return None
    code = _added_lines(body)
    valid, degraded = _ast_valid(code, language)
    return PartialDiff(
        text=body,
        code=code,
        language=language,
        sha256=hashlib.sha256(body.encode("utf-8", errors="replace")).hexdigest()[:16],
        valid=valid,
        closed=closed,
        degraded=degraded,
    )


def partial_checkable_criteria(criteria: list[str]) -> list[str]:
    """Criteria verifiable from a partial diff (no final test/lint output)."""
    selected: list[str] = []
    for criterion in criteria:
        value = str(criterion)
        lowered = value.lower()
        if any(marker.lower() in lowered for marker in EARLY_CHECKABLE_MARKERS):
            selected.append(value)
    return selected
