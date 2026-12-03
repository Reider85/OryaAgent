# AGENTS.md test plan (P-27)

Checklist for the Python AGENTS.md loader (`app/core/agents_md/`). Every item
is covered by the unit tests named below; run them with `uv run pytest
tests/unit/test_agents_md_*.py`.

## Source priority

- [ ] Global directory wins over the project file (`test_agents_md_discovery.py`).
- [ ] Nearest file found from `cwd` up to the worktree root wins in a nested project.
- [ ] `~/…`, absolute and workspace-relative globs are resolved; duplicates by resolved path are removed.
- [ ] Missing/disabled sources produce an empty prompt, not an exception.

## Confinement

- [ ] Untrusted reader/references cannot escape `SourceRef.root`, including symlinks.
- [ ] Trusted (global) sources may read outside the worktree.
- [ ] An untrusted file that references `/etc/passwd` is loaded, but the reference is `[blocked: …]`.

## References

- [ ] Nested `@file` substitution resolves relative to the containing file.
- [ ] Cycles are reported in `errors[]` and replaced with `[circular reference skipped]`.
- [ ] Depth over `ORYA_AGENTS_MD_REFERENCE_MAX_DEPTH` is reported.
- [ ] Missing file is non-fatal: `[missing: …]` plus a warning.
- [ ] `` !`shell` `` runs only for trusted sources; output is time-boxed, capped and framed by `wrap_untrusted()`.
- [ ] `attach()` adds the nearest file at most once per `message_id`.

## Limits and errors

- [ ] Per-file truncation at 256 KB and total-budget trimming drop the last sources first.
- [ ] Non-mapping YAML (`skill:true`) is sanitized and retried; unrecoverable YAML raises `FrontmatterError` and appears in `errors[]` / `on_error`.
- [ ] FS errors are warnings, never exceptions that break a turn.
- [ ] The stable prompt section precedes dynamic git/memory blocks (A-19 prefix).

## Write protection

- [ ] `write`/`edit` refuse `AGENTS.md`, `AGENT.md` and `CLAUDE.md` without explicit approval.
- [ ] `PermissionPolicy.check()` returns `ask` for protected files in every mode, ahead of session/allow-list rules.
- [ ] An explicit approval permits the write for that turn; `always` is not persisted for protected files.
- [ ] Deny rules still win over the protected-file branch.

## Hot reload

- [ ] A changed `mtime` invalidates the mtime-keyed cache and the next turn sees new content.
- [ ] AGENTS.md source signatures participate in the P-09 epoch fingerprint.
