import {
  AlertTriangle,
  CheckCircle2,
  CirclePause,
  FileText,
  ListChecks,
  Terminal,
} from "lucide-react";

const TITLES = {
  completed: "Задача выполнена",
  stopped: "Остановлено досрочно",
  interrupted: "Ожидает подтверждения",
  error: "Ошибка",
};

const OPERATIONS = {
  created: "создан",
  modified: "изменён",
  deleted: "удалён",
};

const ICONS = {
  completed: CheckCircle2,
  stopped: AlertTriangle,
  interrupted: CirclePause,
  error: AlertTriangle,
};

const TONES = {
  completed: "text-emerald-500",
  stopped: "text-amber-500",
  interrupted: "text-amber-500",
  error: "text-destructive",
};

export default function CompletionReport() {
  const status = props.status || "completed";
  const title = props.statusLabel || TITLES[status] || status;
  const Icon = ICONS[status] || CheckCircle2;
  const tone = TONES[status] || "text-emerald-500";
  const files = Array.isArray(props.files) ? props.files : [];
  const checks = Array.isArray(props.checks) ? props.checks : [];
  const remaining = Array.isArray(props.remaining) ? props.remaining : [];
  const checked = checks.filter((c) => c && c.ok).length;

  return (
    <div
      className="orya-report w-full rounded-lg border bg-card/80 px-3 py-2 text-sm shadow-sm"
      data-status={status}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Icon className={`h-4 w-4 shrink-0 ${tone}`} />
        <span className={`font-medium ${tone}`}>{title}</span>
        <span className="ml-auto font-mono text-xs text-muted-foreground">
          {files.length} файл(ов) · {props.actions || 0} действий
        </span>
      </div>

      {props.summary && (
        <div className="mt-2 text-foreground">{String(props.summary)}</div>
      )}

      <div className="mt-2">
        <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
          <FileText className="h-3.5 w-3.5" />
          Изменённые файлы
        </div>
        {files.length === 0 ? (
          <div className="mt-1 text-xs text-muted-foreground">нет</div>
        ) : (
          <ul className="mt-1 space-y-0.5 font-mono text-xs">
            {files.map((file) => (
              <li key={`${file.path}-${file.operation}`} className="truncate">
                <span className="text-foreground">{file.path}</span>
                <span className="text-muted-foreground">
                  {" "}
                  — {OPERATIONS[file.operation] || file.operation}
                  {file.tool ? ` (${file.tool})` : ""}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {checks.length > 0 && (
        <div className="mt-2">
          <div className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
            <Terminal className="h-3.5 w-3.5" />
            Проверки ({checked}/{checks.length} OK)
          </div>
          <ul className="mt-1 space-y-0.5 text-xs">
            {checks.map((check, index) => (
              <li key={index} className="truncate">
                <span
                  className={
                    check.ok ? "text-emerald-500" : "text-destructive"
                  }
                >
                  {check.ok ? "OK" : "FAIL"}
                </span>
                <span className="font-mono text-muted-foreground">
                  {" "}
                  {String(check.command || "")} (exit {String(check.exit_code)})
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {remaining.length > 0 && (
        <div className="mt-2">
          <div className="flex items-center gap-1.5 text-xs font-medium text-amber-500">
            <ListChecks className="h-3.5 w-3.5" />
            Осталось
          </div>
          <ul className="mt-1 list-disc pl-5 text-xs text-amber-500">
            {remaining.map((item, index) => (
              <li key={index}>{String(item)}</li>
            ))}
          </ul>
        </div>
      )}

      {props.stopReason && (
        <div className="mt-1 text-xs text-muted-foreground">
          Причина остановки:{" "}
          <span className="font-mono">{String(props.stopReason)}</span>
        </div>
      )}
    </div>
  );
}
