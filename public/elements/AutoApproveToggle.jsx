import { useState } from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";

export default function AutoApproveToggle() {
  const enabled = Boolean(props.enabled);
  const [busy, setBusy] = useState(false);

  const toggle = async () => {
    setBusy(true);
    try {
      await callAction({
        name: "auto_approve_toggle",
        payload: { value: !enabled },
      });
    } finally {
      setBusy(false);
    }
  };

  const title = enabled
    ? "Auto Approve is ON — actions are approved automatically (hard deny rules still apply)"
    : "Auto Approve is OFF — click to approve all actions by default";

  return (
    <div
      className="orya-auto-approve"
      data-enabled={enabled ? "true" : "false"}
    >
      <button
        type="button"
        role="switch"
        aria-checked={enabled}
        disabled={busy}
        title={title}
        onClick={toggle}
        className="orya-auto-approve-btn flex items-center gap-2 rounded-full border bg-card/95 px-3 py-1.5 text-xs font-medium shadow-md backdrop-blur"
      >
        {enabled ? (
          <ShieldCheck className="h-4 w-4 shrink-0" />
        ) : (
          <ShieldAlert className="h-4 w-4 shrink-0 text-muted-foreground" />
        )}
        <span>Auto Approve</span>
        <span className="orya-auto-approve-state rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold">
          {enabled ? "ON" : "OFF"}
        </span>
        <span className="orya-auto-approve-track relative inline-flex h-3.5 w-7 shrink-0 items-center rounded-full bg-muted">
          <span
            className={`orya-auto-approve-thumb inline-block h-2.5 w-2.5 rounded-full transition-transform ${
              enabled ? "translate-x-3.5" : "translate-x-0.5"
            }`}
          />
        </span>
      </button>
    </div>
  );
}
