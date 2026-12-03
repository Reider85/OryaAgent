"""AGENTS.md loader: discovery, safe reading, references and write protection (P-27)."""

from app.core.agents_md.api import (
    agents_md_signatures,
    parse_agents_md,
    parse_options_for_workspace,
)
from app.core.agents_md.confinement import (
    AGENTS_MD_DIRNAME,
    PROTECTED_FILENAMES,
    ConfinementError,
    ensure_within_root,
    is_protected_file,
)
from app.core.agents_md.context import (
    agents_md_scope,
    approve_protected_file,
    clear_protected_approvals,
    is_protected_file_approved,
    peek_agents_md,
)
from app.core.agents_md.discovery import discover_sources
from app.core.agents_md.frontmatter import FrontmatterError, parse_frontmatter
from app.core.agents_md.models import (
    DiscoverOptions,
    ParsedSource,
    ParseOptions,
    ParseResult,
    ReaderOptions,
    ReadResult,
    SourceRef,
)
from app.core.agents_md.reader import read_source
from app.core.agents_md.references import FILE_REGEX, SHELL_REGEX, attach, substitute

__all__ = [
    "AGENTS_MD_DIRNAME",
    "FILE_REGEX",
    "PROTECTED_FILENAMES",
    "SHELL_REGEX",
    "ConfinementError",
    "DiscoverOptions",
    "FrontmatterError",
    "ParseOptions",
    "ParseResult",
    "ParsedSource",
    "ReaderOptions",
    "ReadResult",
    "SourceRef",
    "agents_md_scope",
    "agents_md_signatures",
    "approve_protected_file",
    "clear_protected_approvals",
    "attach",
    "discover_sources",
    "ensure_within_root",
    "is_protected_file",
    "is_protected_file_approved",
    "parse_agents_md",
    "parse_frontmatter",
    "parse_options_for_workspace",
    "peek_agents_md",
    "read_source",
    "substitute",
]
