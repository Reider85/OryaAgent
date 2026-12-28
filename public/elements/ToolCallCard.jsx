import { useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronRight,
  FileCode2,
  FileDiff,
  FileText,
  FolderTree,
  Loader2,
  Search,
  ShieldAlert,
  TerminalSquare,
  Wrench,
  X,
  Zap,
} from "lucide-react";

const MAX_PREVIEW = 4000;
const MAX_DIFF_LINES = 24;

function iconFor(tool) {
  if (tool === "bash") return TerminalSquare;
  if (tool === "write") return FileCode2;
  if (tool === "edit") return FileDiff;
  if (tool === "read") return FileText;
  if (tool === "grep" || tool === "rg") return Search;
  if (tool === "glob" || tool === "find" || tool === "list" || tool === "ls") {
    return FolderTree;
  }
  return Wrench;
}

function headline(tool, args) {
  if (!args || typeof args !== "object") return "";
  if (tool === "bash") return String(args.command || args.cmd || "");
  if (tool === "grep" || tool === "rg") {
    return [args.pattern, args.path].filter(Boolean).join(" · ");
  }
  if (["glob", "find", "list", "read", "write", "edit"].includes(tool)) {
    return String(args.path || "");
  }
  try {
    const text = JSON.stringify(args);
    return text.length > 120 ? `${text.slice(0, 120)}…` : text;
  } catch {
    return "";
  }
}

function diffLines(tool, args) {
  if (!args || typeof args !== "object") return null;
  const added =
    args.content ?? args.new_string ?? args.new_content ?? args.text ?? null;
  if (typeof added !== "string") return null;
  const lines = [];
  if (tool === "edit" && typeof args.old_string === "string") {
    for (const line of args.old_string.split("\n")) {
      lines.push({ kind: "-", text: line });
    }
  }
  for (const line of added.split("\n")) {
    lines.push({ kind: "+", text: line });
  }
  return lines;
}

function asText(value) {
  if (value == null) return "";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function parseBash(output) {
  const text = asText(output).trim();
  if (!text.startsWith("{")) return null;
  try {
    const parsed = JSON.parse(text);
    if (
      parsed &&
      typeof parsed === "object" &&
      ("stdout" in parsed || "stderr" in parsed || "returncode" in parsed)
    ) {
      return parsed;
    }
  } catch {
    return null;
  }
  return null;
}

function formatDuration(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n < 0) return "";
  return n >= 1000 ? `${(n / 1000).toFixed(1)}s` : `${Math.round(n)}ms`;
}

export default function ToolCallCard() {
  const tool = String(props.tool || "tool");
  const args = props.args;
  const output = props.output;
  const status = props.status || (props.error ? "error" : "running");
  const Icon = iconFor(tool);
  const [open, setOpen] = useState(status === "error");
  const summary = props.summary || headline(tool, args);
  const finished = status === "ok" || status === "error";
  const diff = finished && (tool === "write" || tool === "edit")
    ? diffLines(tool, args)
    : null;
  const bash = finished && tool === "bash" ? parseBash(output) : null;
  const duration = formatDuration(props.durationMs);
  const progress = props.progress;

  const tone =
    status === "running"
      ? "border-sky-500/50"
      : status === "paused"
        ? "border-amber-500/50"
        : status === "error"
          ? "border-destructive/50"
          : "border-border";
  const StatusIcon =
    status === "running"
      ? Loader2
      : status === "paused"
        ? ShieldAlert
        : status === "error"
          ? X
          : Check;
  const statusTone =
    status === "running"
      ? "text-sky-500 animate-spin"
      : status === "paused"
        ? "text-amber-500"
        : status === "error"
          ? "text-destructive"
          : "text-emerald-500";

  const rawOutput = bash
    ? [bash.stdout, bash.stderr].filter(Boolean).join("\n")
    : asText(output);
  const showToggle = rawOutput.length > 0;
  const outputPreview =
    open || rawOutput.length <= MAX_PREVIEW
      ? rawOutput
      : `${rawOutput.slice(0, MAX_PREVIEW)}\n… (+${rawOutput.length - MAX_PREVIEW} chars)`;

  return (
    <div
      className={`orya-tool-card w-full overflow-hidden rounded-lg border bg-card/70 text-sm ${tone}`}
      data-tool={tool}
      data-status={status}
    >
      <div className="flex items-center gap-2 px-3 py-2">
        <Icon className="h-4 w-4 shrink-0 text-muted-foreground" />
        <span className="font-mono text-xs font-semibold">{tool}</span>
        {summary && (
          <span
            className="min-w-0 flex-1 truncate font-mono text-xs text-muted-foreground"
            title={summary}
          >
            {summary}
          </span>
        )}
        <div className="ml-auto flex shrink-0 items-center gap-2 text-[11px] text-muted-foreground">
          {props.fromCache && (
            <span className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-0.5">
              <Zap className="h-3 w-3" /> cached
            </span>
          )}
          {duration && <span className="font-mono">{duration}</span>}
          <StatusIcon className={`h-3.5 w-3.5 ${statusTone}`} />
        </div>
      </div>

      {typeof progress === "number" && (
        <div className="px-3 pb-2">
          <div className="flex items-center justify-between text-[11px] text-muted-foreground">
            <span className="truncate">{String(props.progressMessage || "")}</span>
            <span className="font-mono">{Math.round(progress * 100)}%</span>
          </div>
          <div className="mt-1 h-1 overflow-hidden rounded-full bg-muted">
            <div
              className="h-full rounded-full bg-sky-500 transition-all"
              style={{ width: `${Math.max(0, Math.min(100, progress * 100))}%` }}
            />
          </div>
        </div>
      )}

      {status === "running" && typeof progress !== "number" && (
        <div className="px-3 pb-2 text-xs text-muted-foreground">running…</div>
      )}
      {status === "paused" && (
        <div className="px-3 pb-2 text-xs text-amber-500">
          waiting for approval — not executed yet
        </div>
      )}

      {diff && diff.length > 0 && (
        <div className="mx-3 mb-2 overflow-hidden rounded border bg-muted/40 font-mono text-[11px] leading-5">
          {diff.slice(0, MAX_DIFF_LINES).map((line, index) => (
            <div
              key={index}
              className={
                line.kind === "+"
                  ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
                  : "bg-red-500/10 text-red-600 dark:text-red-400"
              }
            >
              <span className="inline-block w-5 select-none opacity-60">
                {line.kind}
              </span>
              {line.text || " "}
            </div>
          ))}
          {diff.length > MAX_DIFF_LINES && (
            <div className="px-2 py-1 text-muted-foreground">
              … (+{diff.length - MAX_DIFF_LINES} lines)
            </div>
          )}
        </div>
      )}

      {status === "error" && props.error && (
        <div className="mx-3 mb-2 rounded border border-destructive/40 bg-destructive/10 px-2 py-1.5 text-xs text-destructive">
          {String(props.error)}
        </div>
      )}

      {showToggle && (
        <div className="border-t">
          <button
            type="button"
            className="flex w-full items-center gap-1.5 px-3 py-1.5 text-left text-[11px] text-muted-foreground hover:bg-accent"
            onClick={() => setOpen((value) => !value)}
          >
            {open ? (
              <ChevronDown className="h-3.5 w-3.5" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5" />
            )}
            <span>{open ? "Hide output" : "Show output"}</span>
            {bash && "returncode" in bash && (
              <span
                className={`ml-auto font-mono ${
                  Number(bash.returncode) === 0
                    ? "text-emerald-600 dark:text-emerald-400"
                    : "text-destructive"
                }`}
              >
                exit {String(bash.returncode)}
              </span>
            )}
          </button>
          {open && (
            <pre className="max-h-80 overflow-auto bg-muted/30 px-3 py-2 font-mono text-[11px] leading-5 whitespace-pre-wrap">
              {outputPreview}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
