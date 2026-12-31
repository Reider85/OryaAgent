"""Permission policy (M-13) — the ask-before-destructive gate for tool calls.

Implements the decision layer between the agent-loop (M-04) and tool
execution: every pending tool call is checked against the deny-list, the
session allowlist, the allow-list and finally the mode-specific interrupt
rules. The graph's ``human`` node consumes :meth:`PermissionPolicy.check`
and turns ``ask`` decisions into LangGraph ``interrupt()`` pauses that the
UI (M-16) answers with ``resume_command("approve" | "deny" | "always")``.

Decision tree (ADR-004, `analytics/spec/ADR-004-permissions-default-ask.md`)::

    ToolCall -> deny-list          -> DENY   (always, wins over everything)
             -> agent-mode gate     -> DENY   (plan/architect read-only, P-40)
             -> global safety gates -> DENY/ASK (chmod, git, web_fetch, pkg)
             -> session allowlist  -> ALLOW  ("don't ask again" this session)
             -> allow-list         -> ALLOW  (bypasses the permission mode)
              -> mode               -> strict:    ask on write/edit/bash
                                      permissive: ask on bash with rm/mv/sudo
                                      auto:       allow, except sensitive paths
                                      otherwise  ALLOW

``auto`` is only reachable when the bash sandbox is enabled and available
(P-08): production entry points downgrade it to ``strict`` otherwise.

The UI's ``auto_approve`` toggle sits between the hard safety gates and the
soft ``ask`` gates: once deny rules and the read-only agent-mode gate pass,
every ``ask`` becomes ``allow`` (with an audit span).

Explicit user commands (``/learn``, ``/memory/*``) never interrupt — the
user asked for them on purpose (PROMPT_MVP M-13).

Batch semantics: if any call in one AI message is refused (by a rule or by
the user), the whole batch is refused — providers require exactly one
``ToolMessage`` per tool-call id, so a partially executed batch would
desync the conversation history.

Rules live in :class:`PermissionConfig` — built-in defaults from ADR-004,
optionally overridden per user in ``~/.orya/permissions.yml`` (see
``permissions_path`` in the settings). The file is never written by this
module; when it is absent the defaults apply.

Usage::

    from app.core.permissions import PermissionPolicy, get_policy

    policy = get_policy()  # mode + rules from the settings
    policy.should_interrupt("bash", {"command": "rm -rf build"})  # True (strict)
    policy.check({"name": "bash", "args": {"command": "ls"}}).action  # "allow"
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from app.core.agent_modes import (
    DEFAULT_AGENT_MODE,
    mode_allows_tool,
    normalize_agent_mode,
)
from app.core.agents_md.confinement import is_protected_file
from app.core.config import Settings, get_settings
from app.core.observability.spans import emit_span
from app.tools._file_ops import chmod_mode_allowed
from app.tools._validators import hostname_of
from app.tools.sandbox import is_sensitive_path, sandbox_capability

logger = logging.getLogger(__name__)

#: All permission modes accepted by the policy (P-08 adds ``auto``).
PERMISSION_MODES = ("strict", "permissive", "auto")

#: Tools that require approval under the ``strict`` policy (PROMPT_MVP M-13).
STRICT_INTERRUPT_TOOLS = frozenset(
    {
        "write",
        "edit",
        "bash",
        "delete",
        "mkdir",
        "move",
        "copy",
        "chmod",
        "pkg",
        "lsp_format",
        "lsp_organize_imports",
        "lsp_rename",
        "lsp.format",
        "lsp.organize_imports",
        "lsp.rename",
    }
)

#: ``permissive`` only interrupts bash commands that look destructive.
PERMISSIVE_BASH_RE = re.compile(r"\b(rm|mv|sudo)\b")

#: P-36: git subcommands grouped by risk. Read-only ones are allowlisted,
#: writes ask by default and network operations always ask (no persistence).
GIT_READ_ONLY_SUBCOMMANDS = frozenset({"status", "diff", "log", "branch"})
GIT_WRITE_SUBCOMMANDS = frozenset({"add", "commit", "stash"})
GIT_NETWORK_SUBCOMMANDS = frozenset({"push", "pull"})
GIT_UNSAFE_FLAGS_RE = re.compile(
    r"--force-with-lease|--force|--no-verify|[\"'](drop|clear)[\"']"
)

#: P-37: package indexes/registries must come from settings, never the model.
PKG_UNSAFE_ARGS_RE = re.compile(
    r"--(?:index-url|extra-index-url|registry|trusted-host|proxy|cert)\b|\"-i\""
)
PKG_APPROVAL_ACTIONS = frozenset({"install", "audit"})

#: Explicit user commands that never trigger an interrupt (PROMPT_MVP M-13).
TRUSTED_TOOLS = frozenset({"learn"})
TRUSTED_PREFIXES = ("memory/",)


@dataclass(frozen=True)
class Rule:
    """One allow/deny pattern (ADR-004 ``Rule``)."""

    tool: str
    pattern: str
    action: Literal["allow", "deny"]
    description: str = ""
    _regex: re.Pattern[str] | None = field(
        default=None, init=False, repr=False, compare=False
    )

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "_regex", re.compile(self.pattern))
        except re.error as exc:
            logger.warning(
                "Invalid permission pattern %r (%s); rule disabled",
                self.pattern,
                exc,
            )
            object.__setattr__(self, "_regex", None)

    @property
    def disabled(self) -> bool:
        """True when the pattern failed to compile (rule never matches)."""
        return self._regex is None

    def matches(self, tool_name: str, text: str) -> bool:
        """True when the rule applies to ``tool_name`` and ``text`` matches."""
        if self._regex is None:
            return False
        if self.tool not in (tool_name, "*"):
            return False
        return self._regex.search(text) is not None


#: Built-in deny-list (ADR-004) — catastrophic patterns, matched anywhere
#: in the command and checked before everything else.
DEFAULT_DENY_RULES = (
    Rule(
        tool="bash",
        pattern=r"rm\s+-rf?\s+/(\s|$)",
        action="deny",
        description="rm -rf / — recursive root deletion",
    ),
    Rule(
        tool="bash",
        pattern=r":\(\)\s*\{\s*:\|:&\s*\}\s*;",
        action="deny",
        description="fork bomb",
    ),
    Rule(
        tool="bash",
        pattern=r"dd\s+if=.*of=/dev/(sd|nvme|hd)",
        action="deny",
        description="dd to disk device",
    ),
    Rule(
        tool="bash",
        pattern=r"mkfs\.",
        action="deny",
        description="filesystem format",
    ),
    Rule(
        tool="bash",
        pattern=r">\s*/dev/(sd|nvme|hd)",
        action="deny",
        description="redirect to disk device",
    ),
    Rule(
        tool="bash",
        pattern=r"chmod\s+(-R\s+)?777\s+/",
        action="deny",
        description="chmod 777 on root",
    ),
    Rule(
        tool="bash",
        pattern=r"curl\s+.*\|\s*(sh|bash|zsh)",
        action="deny",
        description="piped remote script execution",
    ),
    Rule(
        tool="bash",
        pattern=r"wget\s+.*\|\s*(sh|bash|zsh)",
        action="deny",
        description="piped remote script execution",
    ),
)

DEFAULT_ALLOW_RULES = (
    Rule(
        tool="bash",
        pattern=r"^ls(\s+|$).*",
        action="allow",
        description="ls and arguments",
    ),
    Rule(
        tool="bash",
        pattern=r"^cat\s+[^|;&]*",
        action="allow",
        description="cat files (no pipes/chains)",
    ),
    Rule(tool="bash", pattern=r"^pwd\s*$", action="allow"),
    Rule(
        tool="bash",
        pattern=r"^git\s+(status|diff|log|branch)(\s+|$).*",
        action="allow",
        description="git read commands",
    ),
    Rule(tool="bash", pattern=r"^grep(\s+|$).*", action="allow"),
    Rule(tool="bash", pattern=r"^find\s+[^|;&]*", action="allow"),
    Rule(tool="bash", pattern=r"^head\s+[^|;&]*", action="allow"),
    Rule(tool="bash", pattern=r"^tail\s+[^|;&]*", action="allow"),
    Rule(tool="bash", pattern=r"^wc\s+[^|;&]*", action="allow"),
    Rule(tool="read", pattern=r".*", action="allow"),
    Rule(tool="glob", pattern=r".*", action="allow"),
    Rule(tool="grep", pattern=r".*", action="allow"),
    Rule(
        tool="list",
        pattern=r".*",
        action="allow",
        description="read-only directory listing (P-35)",
    ),
    Rule(
        tool="find",
        pattern=r".*",
        action="allow",
        description="read-only name-pattern search (P-35)",
    ),
    Rule(
        tool="git",
        pattern=r"^(status|diff|log|branch)(\s|$)",
        action="allow",
        description="read-only git commands (P-36)",
    ),
    Rule(
        tool="oriahs_search",
        pattern=r".*",
        action="allow",
        description="read-only semantic codebase search (P-01)",
    ),
    Rule(
        tool="oriahs_index",
        pattern=r".*",
        action="allow",
        description="incremental project indexing (P-02)",
    ),
    Rule(
        tool="code_chunker",
        pattern=r".*",
        action="allow",
        description="read-only AST-aware code chunking (P-03)",
    ),
    Rule(
        tool="oriahs_wait_index",
        pattern=r".*",
        action="allow",
        description="read-only indexing status poll (P-04)",
    ),
    Rule(
        tool="reindex_codebase",
        pattern=r".*",
        action="allow",
        description="git-aware codebase reindex (P-05)",
    ),
    Rule(
        tool="lsp_call_hierarchy",
        pattern=r".*",
        action="allow",
        description="read-only LSP call hierarchy (P-32)",
    ),
    Rule(
        tool="web_search",
        pattern=r".*",
        action="allow",
        description="read-only public web search (P-33)",
    ),
    Rule(
        tool="web_fetch",
        pattern=r".*",
        action="allow",
        description="read-only public web fetch (P-33)",
    ),
    Rule(
        tool="todo_write",
        pattern=r".*",
        action="allow",
        description="session-local plan update (P-34)",
    ),
    Rule(
        tool="todo_read",
        pattern=r".*",
        action="allow",
        description="read-only plan lookup (P-34)",
    ),
    Rule(
        tool="task",
        pattern=r".*",
        action="allow",
        description="bounded read-only subagent delegation (P-34)",
    ),
)


def _parse_rules(
    entries: Any,
    action: Literal["allow", "deny"],
    fallback: tuple[Rule, ...],
) -> list[Rule]:
    """Parse a YAML rule list; a missing/invalid list falls back to defaults."""
    if entries is None:
        return list(fallback)
    if not isinstance(entries, list):
        logger.warning(
            "permissions.yml: %s_rules must be a list; using defaults", action
        )
        return list(fallback)
    rules: list[Rule] = []
    for entry in entries:
        if not isinstance(entry, dict) or "pattern" not in entry:
            logger.warning(
                "permissions.yml: skipping invalid %s rule entry: %r", action, entry
            )
            continue
        rule = Rule(
            tool=str(entry.get("tool", "*")),
            pattern=str(entry["pattern"]),
            action=action,
            description=str(entry.get("description", "")),
        )
        if rule.disabled:
            continue  # invalid pattern already logged by Rule
        rules.append(rule)
    return rules


@dataclass
class PermissionConfig:
    """Allow/deny rule lists backing a :class:`PermissionPolicy`."""

    allow_rules: list[Rule] = field(default_factory=list)
    deny_rules: list[Rule] = field(default_factory=list)

    @classmethod
    def default(cls) -> PermissionConfig:
        return cls(
            allow_rules=list(DEFAULT_ALLOW_RULES),
            deny_rules=list(DEFAULT_DENY_RULES),
        )

    @classmethod
    def load(cls, path: Path | None = None) -> PermissionConfig:
        """Load rules from ``~/.orya/permissions.yml``; missing file -> defaults.

        A present key (even an empty list) replaces the built-in list for
        that section; an absent key keeps the default. Invalid files or
        entries log a warning and degrade to defaults instead of crashing.
        """
        if path is None or not path.exists():
            return cls.default()
        try:
            with path.open(encoding="utf-8") as fh:
                data = yaml.safe_load(fh) or {}
        except (OSError, yaml.YAMLError) as exc:
            logger.warning("Cannot read %s (%s); using default rules", path, exc)
            return cls.default()
        if not isinstance(data, dict):
            logger.warning("%s must contain a YAML mapping; using default rules", path)
            return cls.default()
        return cls(
            allow_rules=_parse_rules(
                data.get("allow_rules"), "allow", DEFAULT_ALLOW_RULES
            ),
            deny_rules=_parse_rules(data.get("deny_rules"), "deny", DEFAULT_DENY_RULES),
        )


@dataclass(frozen=True)
class Decision:
    """Outcome of a permission check (ADR-004 ``Decision``)."""

    action: Literal["allow", "deny", "ask"]
    reason: str = ""
    no_persist: bool = False


def _rule_text(tool_name: str, args: Mapping[str, Any]) -> str:
    """Serialize tool args to the text rule patterns are matched against."""
    if tool_name == "bash":
        return str(args.get("command", ""))
    if tool_name in {"read", "write", "edit"}:
        return str(args.get("path", ""))
    if tool_name == "grep":
        return f"{args.get('pattern', '')} {args.get('path', args.get('glob_pattern', '*'))}"
    if tool_name == "git":
        subcommand = str(args.get("subcommand", ""))
        rest = {key: value for key, value in args.items() if key != "subcommand"}
        return f"{subcommand} {json.dumps(rest, sort_keys=True, default=str)}"
    if tool_name == "pkg":
        ecosystem = str(args.get("ecosystem", ""))
        action = str(args.get("action", ""))
        rest = {
            key: value
            for key, value in args.items()
            if key not in {"ecosystem", "action"}
        }
        return f"{ecosystem} {action} {json.dumps(rest, sort_keys=True, default=str)}"
    return json.dumps(args, sort_keys=True, default=str)


_PROTECTED_TOOLS = frozenset(
    {"write", "edit", "delete", "mkdir", "move", "copy", "chmod", "git"}
)
_PROTECTED_PATH_KEYS = ("path", "dir_path", "root", "src", "dst", "paths")


def _protected_path(args: Mapping[str, Any]) -> str | None:
    """Return the first protected path in a file-operation call, if any."""
    for key in _PROTECTED_PATH_KEYS:
        value = args.get(key)
        if isinstance(value, str) and value and is_protected_file(value):
            return value
        if isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str) and item and is_protected_file(item):
                    return item
    return None


def _web_fetch_host_allowed(url: str) -> bool:
    """P-33: empty allowlist = unrestricted; otherwise exact/subdomain match."""
    allowed = [host.lower() for host in get_settings().web_fetch_allowlist_list]
    if not allowed:
        return True
    host = hostname_of(url)
    if not host:
        return False
    return any(host == name or host.endswith(f".{name}") for name in allowed)


def _session_allowed_tools(session_state: Mapping[str, Any] | None) -> set[str]:
    """Extract the ``allowed_tools`` set from a session-state mapping."""
    if not session_state:
        return set()
    tools = session_state.get("allowed_tools") or ()
    return {str(name) for name in tools}


class PermissionPolicy:
    """M-13 permission policy: decide whether a tool call needs approval.

    Implements the ``PolicyLike`` contract of the agent graph (M-04):
    :meth:`check` returns a :class:`Decision`; the graph's ``human`` node
    pauses on ``ask`` via ``interrupt()``. :meth:`should_interrupt` is the
    single-call convenience wrapper from PROMPT_MVP M-13.

    Args:
        mode: ``"strict"`` / ``"permissive"`` / ``"auto"`` permission policy;
            defaults to the ``permission_policy`` setting.
        agent_mode: ``"build"`` / ``"plan"`` / ``"architect"`` agent mode
            (P-40). Kept separate from ``mode``: read-only modes add a
            fail-closed gate before session/allow-list/mode rules.
        config: Rule lists; defaults to ``permissions_path`` on disk.
        auto_approve: UI «Auto Approve» toggle — turns every soft ``ask``
            decision into ``allow`` after the hard deny / read-only gates.
    """

    def __init__(
        self,
        mode: str | None = None,
        agent_mode: str = DEFAULT_AGENT_MODE,
        *,
        config: PermissionConfig | None = None,
        auto_approve: bool = False,
    ) -> None:
        if mode is None:
            mode = get_settings().permission_policy
        if mode not in PERMISSION_MODES:
            raise ValueError(
                f"Unknown permission mode {mode!r}; expected one of {PERMISSION_MODES}"
            )
        self.mode = mode
        self.agent_mode = normalize_agent_mode(agent_mode)
        self.auto_approve = bool(auto_approve)
        if config is None:
            config = PermissionConfig.load(get_settings().permissions_path)
        self.config = config
        self._session_allowed: set[str] = set()

    def _gate(self, decision: Decision, tool_name: str, text: str) -> Decision:
        """Apply the Auto Approve override to a soft ``ask`` gate and audit it."""
        if self.auto_approve and decision.action == "ask":
            decision = Decision("allow", f"auto approve: {decision.reason}")
        self._emit_permission_span(tool_name, decision, text)
        return decision

    def _read_only_denial(self, name: str, git_subcommand: str) -> Decision | None:
        """P-40 agent-mode gate: deny anything a read-only mode forbids.

        ``None`` means the call is compatible with the active agent mode and
        must continue through the remaining safety/permission gates. The
        explicit allowlist lives in ``app.core.agent_modes``; ``git`` is
        special-cased because read-only modes allow only its read subcommands.
        """
        if self.agent_mode == DEFAULT_AGENT_MODE:
            return None
        suffix = f"agent mode {self.agent_mode} is read-only"
        if name == "git":
            if git_subcommand in GIT_READ_ONLY_SUBCOMMANDS:
                return None
            return Decision(
                "deny", f"git {git_subcommand or '(missing)'} is not allowed: {suffix}"
            )
        if name == "pkg":
            return Decision("deny", f"pkg is not allowed: {suffix}")
        if not mode_allows_tool(self.agent_mode, name):
            return Decision("deny", f"{name} is not allowed: {suffix}")
        return None

    def check(
        self,
        tool_call: Mapping[str, Any],
        session_state: Mapping[str, Any] | None = None,
    ) -> Decision:
        """Decide for one pending tool call: ``allow`` / ``deny`` / ``ask``.

        ``tool_call`` is the LangChain tool-call dict (``{"name", "args"}``).
        ``session_state`` may carry an ``allowed_tools`` collection (tools
        the user approved with "don't ask again" in this session).
        """
        name = str(tool_call.get("name", ""))
        args = tool_call.get("args") or {}
        git_subcommand = str(args.get("subcommand", "")) if name == "git" else ""
        text = _rule_text(name, args)
        mode_denial = self._read_only_denial(name, git_subcommand)

        # 1. Deny-list wins over everything, including the session allowlist.
        for rule in self.config.deny_rules:
            if rule.matches(name, text):
                logger.info("Permission deny: %s matched %r", name, rule.pattern)
                decision = Decision(
                    "deny", rule.description or f"denied by rule {rule.pattern}"
                )
                # A-03: Emit permission audit span for deny (with security incident)
                self._emit_permission_span(name, decision, text)
                return decision

        # 2. Explicit user commands never interrupt (PROMPT_MVP M-13), but
        # cannot bypass the P-40 agent-mode gate either.
        if name in TRUSTED_TOOLS or name.startswith(TRUSTED_PREFIXES):
            if mode_denial is not None:
                self._emit_permission_span(name, mode_denial, text, mode_reason=True)
                return mode_denial
            decision = Decision("allow", "explicit user command")
            # A-03: Emit permission audit span for trusted tools
            self._emit_permission_span(name, decision, "")
            return decision

        # P-40: agent-mode gate — before every non-deny-rule safety gate,
        # session allowlist, allow-list and permission-mode rules. Read-only
        # tools fall through to the existing gates below.
        if mode_denial is not None:
            self._emit_permission_span(name, mode_denial, text, mode_reason=True)
            return mode_denial

        if name == "chmod" and (
            not chmod_mode_allowed(str(args.get("mode", "")))
            or bool(args.get("recursive"))
        ):
            decision = Decision("deny", "chmod mode not in the safe allowlist (P-35)")
            self._emit_permission_span(name, decision, text)
            return decision

        # P-36: unsafe git options are denied before any allowlist can
        # bypass them (same fail-closed ordering as chmod / web_fetch).
        if name == "git" and GIT_UNSAFE_FLAGS_RE.search(text):
            decision = Decision("deny", "unsafe git option (P-36)")
            self._emit_permission_span(name, decision, text)
            return decision

        # P-33: a configured domain allowlist wins over session/allow rules —
        # an unknown host goes through the human node (approval is per-call).
        if name == "web_fetch" and not _web_fetch_host_allowed(
            str(args.get("url", ""))
        ):
            return self._gate(
                Decision(
                    "ask",
                    "web_fetch host not in ORYA_WEB_FETCH_ALLOWLIST",
                    no_persist=True,
                ),
                name,
                text,
            )

        # P-37: model-supplied indexes/registries are always denied.
        if name == "pkg" and PKG_UNSAFE_ARGS_RE.search(text):
            decision = Decision("deny", "unsafe package index option (P-37)")
            self._emit_permission_span(name, decision, text)
            return decision

        # P-36: git network operations ask by default in every mode unless an
        # explicit allow rule (or a session approval) covered them above.
        if name == "git" and git_subcommand in GIT_NETWORK_SUBCOMMANDS:
            return self._gate(
                Decision(
                    "ask",
                    "git network operation requires approval (P-36)",
                    no_persist=True,
                ),
                name,
                text,
            )

        # P-37: install/audit always ask (no session persistence).
        if name == "pkg" and str(args.get("action", "")) in PKG_APPROVAL_ACTIONS:
            return self._gate(
                Decision(
                    "ask",
                    "pkg install/audit requires approval (P-37)",
                    no_persist=True,
                ),
                name,
                text,
            )

        protected = _protected_path(args) if name in _PROTECTED_TOOLS else None
        if protected is not None:
            decision = Decision(
                "ask",
                "protected AGENTS.md file requires explicit approval",
                no_persist=True,
            )
            if self.auto_approve:
                # The FS tools check the per-turn approval ContextVar; the
                # human node is skipped when Auto Approve is on.
                from app.core.agents_md.context import approve_protected_file

                approve_protected_file(protected)
            return self._gate(decision, name, text)

        # auto (P-08): credentials always require approval (ADR-004), even
        # when an allow-list rule or a session approval would bypass the mode.
        if self.mode == "auto" and is_sensitive_path(text):
            return self._gate(
                Decision("ask", "sensitive path requires approval (auto mode)"),
                name,
                text,
            )

        # 3. Session allowlist ("Approve & don't ask again for this tool").
        if name in self._session_allowed | _session_allowed_tools(session_state):
            decision = Decision("allow", "session allowlist")
            # A-03: Emit permission audit span for session allowlist
            self._emit_permission_span(name, decision, text)
            return decision

        # 4. Allow-list bypasses the mode (ADR-004: matches ask-mode).
        for rule in self.config.allow_rules:
            if rule.matches(name, text):
                decision = Decision("allow", rule.description or "allow-list")
                # A-03: Emit permission audit span for allow-list
                self._emit_permission_span(name, decision, text)
                return decision

        # P-36: git write subcommands ask by default in every mode unless an
        # explicit allow rule (or a session approval) covered them above.
        if name == "git" and git_subcommand in GIT_WRITE_SUBCOMMANDS:
            return self._gate(
                Decision("ask", "git write operation requires approval (P-36)"),
                name,
                text,
            )

        # 5. Mode-specific interrupt rules.
        if self.mode == "strict":
            if name in STRICT_INTERRUPT_TOOLS:
                return self._gate(
                    Decision("ask", f"{name} requires approval (strict mode)"),
                    name,
                    text,
                )
            decision = Decision("allow")
            # A-03: Emit permission audit span for allow in strict mode
            self._emit_permission_span(name, decision, text)
            return decision

        # auto (P-08): everything not matched above is allowed inside sandbox.
        if self.mode == "auto":
            decision = Decision("allow", "sandbox auto mode")
            self._emit_permission_span(name, decision, text)
            return decision

        # permissive: only bash with rm/mv/sudo is worth a prompt.
        if name == "bash" and PERMISSIVE_BASH_RE.search(text):
            return self._gate(
                Decision(
                    "ask", "bash with rm/mv/sudo requires approval (permissive mode)"
                ),
                name,
                text,
            )
        decision = Decision("allow")

        # A-03: Emit permission audit span
        self._emit_permission_span(name, decision, text)
        return decision

    def should_interrupt(
        self,
        tool_name: str,
        args: Mapping[str, Any] | None = None,
        session_state: Mapping[str, Any] | None = None,
    ) -> bool:
        """PROMPT_MVP M-13 contract: does this call need user approval?"""
        decision = self.check({"name": tool_name, "args": args or {}}, session_state)
        return decision.action == "ask"

    def _emit_permission_span(
        self,
        tool_name: str,
        decision: Decision,
        text: str,
        *,
        mode_reason: bool = False,
    ) -> None:
        """Emit agent.permission span (A-03 audit-log spans)."""
        try:
            settings = get_settings()
            if not settings.permission_audit_enabled:
                return

            attributes = {
                "permission.tool": tool_name,
                "permission.action": decision.action,
                "permission.reason": decision.reason,
                "permission.mode": self.mode,
                "permission.agent_mode": self.agent_mode,
            }
            if self.auto_approve:
                attributes["permission.auto_approve"] = "true"
            # P-40: distinguish a read-only agent-mode denial from a deny-rule.
            if mode_reason:
                attributes["permission.mode_reason"] = "true"

            # A-03: security.incident=true on deny-rule matches
            if decision.action == "deny" and not mode_reason:
                # Check if deny came from a deny-rule (not just mode)
                for rule in self.config.deny_rules:
                    if rule.matches(tool_name, text):
                        attributes["security.incident"] = "true"
                        attributes["permission.rule"] = rule.pattern
                        break

            emit_span(
                span_type="agent.permission",
                name=f"agent.permission:{tool_name}",
                attributes=attributes,
                status=decision.action,
                provider="",  # Not applicable for permission spans
                model="",  # Not applicable for permission spans
            )
        except (
            Exception
        ):  # pragma: no cover - defensive: observability never breaks the agent
            logger.warning("Permission span emission failed", exc_info=True)

    def record_session_allow(self, tool_name: str) -> None:
        """Remember "Approve & don't ask again for this tool in session"."""
        if tool_name:
            self._session_allowed.add(tool_name)

    def session_allowed_tools(self) -> set[str]:
        """Tools approved through the session allowlist (M-13).

        Lets a caller move the allowlist onto a freshly built policy when
        the settings change (M-24 ``/sessions`` policy cache).
        """
        return set(self._session_allowed)


def _resolve_mode(mode: str | None, settings: Settings) -> str:
    """Validate a requested mode and enforce "auto only inside a sandbox" (P-08)."""
    resolved = mode or settings.permission_policy
    if resolved not in PERMISSION_MODES:
        logger.warning("Unknown permission mode %r; using 'strict'", resolved)
        return "strict"
    if resolved == "auto" and (
        not settings.sandbox_enabled or sandbox_capability() is None
    ):
        logger.warning("auto mode requires an available sandbox (P-08); using 'strict'")
        return "strict"
    return resolved


def get_policy(
    mode: str | None = None,
    *,
    agent_mode: str = DEFAULT_AGENT_MODE,
    config_path: Path | None = None,
    auto_approve: bool = False,
) -> PermissionPolicy:
    """Build the permission policy from the settings (M-13 entry point)."""
    settings = get_settings()
    config = PermissionConfig.load(config_path or settings.permissions_path)
    return PermissionPolicy(
        _resolve_mode(mode, settings),
        agent_mode,
        config=config,
        auto_approve=auto_approve,
    )


def build_policy(
    mode: str | None = None,
    *,
    allow_patterns: Sequence[str] = (),
    agent_mode: str = DEFAULT_AGENT_MODE,
    config_path: Path | None = None,
    auto_approve: bool = False,
) -> PermissionPolicy:
    """Build a policy from settings plus per-client overrides (M-17/M-24).

    The API accepts the UI's settings panel state (model aside) with each
    request: ``mode`` selects ``strict``/``permissive``/``auto`` (``None`` or an
    unknown value falls back to the configured default / ``strict``; ``auto``
    falls back to ``strict`` unless a sandbox is enabled and available — P-08)
    and ``allow_patterns`` adds extra
    ``tool="*"`` allow rules on top of ``~/.orya/permissions.yml`` — the
    «Allow List» textarea of the settings panel.

    ``agent_mode`` (P-40) selects the read-only mode gate independently of
    ``mode``; ``build`` keeps the pre-P-40 behaviour. ``auto_approve`` is the
    UI toggle that turns every soft ``ask`` gate into ``allow`` while keeping
    hard deny rules and the read-only agent-mode gate.

    Returns a full :class:`PermissionPolicy` (the ``PolicyLike`` the
    graph consumes).
    """
    settings = get_settings()
    resolved = _resolve_mode(mode, settings)

    config = PermissionConfig.load(config_path or settings.permissions_path)
    extra = [
        Rule(
            tool="*",
            pattern=pattern.strip(),
            action="allow",
            description="UI allow-list rule",
        )
        for pattern in allow_patterns
        if pattern.strip()
    ]
    if extra:
        config = PermissionConfig(
            allow_rules=[*config.allow_rules, *extra],
            deny_rules=config.deny_rules,
        )
    return PermissionPolicy(
        resolved, agent_mode, config=config, auto_approve=auto_approve
    )
