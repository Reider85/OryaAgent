import { useEffect, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  CirclePause,
  Loader2,
  ShieldAlert,
  Square,
} from "lucide-react";

const LABELS = {
  idle: "Idle",
  running: "Running",
  waiting_permission: "Waiting for approval",
  paused: "Paused",
  done: "Done",
  error: "Error",
  stopped: "Stopped",
};

const ICONS = {
  idle: CirclePause,
  running: Loader2,
  waiting_permission: ShieldAlert,
  paused: CirclePause,
  done: CheckCircle2,
  error: AlertTriangle,
  stopped: Square,
};

function formatElapsed(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const m = Math.floor(s / 60);
  const tail = String(s % 60).padStart(2, "0");
  return m > 0 ? `${m}:${tail}` : `${s}s`;
}

export default function TurnStatus() {
  const status = props.status || "running";
  const startedAt = Number(props.startedAt || Date.now());
  const [now, setNow] = useState(Date.now());

  useEffect(() => {
    if (status !== "running" && status !== "waiting_permission") return;
    const timer = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(timer);
  }, [status]);

  const Icon = ICONS[status] || Loader2;
  const label = LABELS[status] || status;
  const active = status === "running" || status === "waiting_permission";
  const planDone = Number(props.planDone || 0);
  const planTotal = Number(props.planTotal || 0);
  const percent = planTotal > 0 ? Math.min(100, (planDone / planTotal) * 100) : 0;
  const elapsed = active
    ? Math.max(0, (now - startedAt) / 1000)
    : Number(props.elapsed || 0);
  const toolsDone = Number(props.toolsDone || 0);

  const tone =
    status === "waiting_permission" || status === "paused"
      ? "text-amber-500"
      : status === "error"
        ? "text-destructive"
        : status === "done"
          ? "text-emerald-500"
          : status === "stopped"
            ? "text-orange-500"
            : "text-sky-500";

  return (
    <div
      className="orya-status w-full rounded-lg border bg-card/80 px-3 py-2 text-sm shadow-sm"
      data-status={status}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Icon className={`h-4 w-4 shrink-0 ${tone} ${active ? "animate-pulse" : ""}`} />
        <span className={`font-medium ${tone}`}>{label}</span>
        <span className="font-mono text-xs text-muted-foreground">
          {formatElapsed(elapsed)}
        </span>
        {props.tool && (
          <span className="min-w-0 truncate rounded bg-muted px-1.5 py-0.5 font-mono text-xs">
            {String(props.tool)}
          </span>
        )}
        <div className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
          {toolsDone > 0 && <span>{toolsDone} tool{toolsDone === 1 ? "" : "s"}</span>}
          {props.mode && <span className="rounded bg-muted px-1.5 py-0.5">{props.mode}</span>}
        </div>
      </div>

      {planTotal > 0 && (
        <div className="mt-2 flex items-center gap-2">
          <div className="h-1 flex-1 overflow-hidden rounded-full bg-muted">
            <div
              className="h-full rounded-full bg-emerald-500 transition-all duration-300"
              style={{ width: `${percent}%` }}
            />
          </div>
          <span className="font-mono text-[11px] text-muted-foreground">
            {planDone}/{planTotal}
          </span>
        </div>
      )}

      {status === "running" && planTotal === 0 && (
        <div className="orya-status-bar mt-2 h-1 overflow-hidden rounded-full bg-muted">
          <div className="orya-status-indeterminate h-full rounded-full" />
        </div>
      )}

      {status === "waiting_permission" && (
        <div className="mt-1.5 text-xs text-amber-500">
          Approve or deny the pending tool call to continue — nothing is running.
        </div>
      )}
      {status === "stopped" && props.stopReason && (
        <div className="mt-1 text-xs text-muted-foreground">
          Stop reason: <span className="font-mono">{String(props.stopReason)}</span>
        </div>
      )}
      {status === "error" && props.error && (
        <div className="mt-1 truncate text-xs text-destructive" title={String(props.error)}>
          {String(props.error)}
        </div>
      )}
    </div>
  );
}
