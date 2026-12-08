import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ArrowUp,
  Check,
  ChevronRight,
  Folder,
  FolderOpen,
  Search,
  X,
} from "lucide-react";

export default function FolderPicker() {
  const dirs = props.dirs || [];
  const current = props.path || "";
  const opened = props.opened || "";
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);

  const filtered = dirs.filter((entry) =>
    String(entry.name || "")
      .toLowerCase()
      .includes(query.toLowerCase())
  );

  const invoke = async (name, payload) => {
    setBusy(true);
    try {
      await callAction({ name, payload });
    } finally {
      setBusy(false);
    }
  };

  const select = (path) => invoke("picker_open", { path });
  const navigate = (path) => invoke("picker_nav", { path });

  return (
    <div className="w-full rounded-lg border bg-card text-sm shadow-sm">
      <div className="flex items-center gap-2 border-b px-3 py-2">
        <FolderOpen className="h-5 w-5 shrink-0 text-primary" />
        <div className="min-w-0 flex-1">
          <div className="text-xs font-medium text-muted-foreground">
            Current folder
          </div>
          <div className="truncate font-mono text-xs" title={current}>
            {current}
          </div>
        </div>
        {props.parent && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={busy}
            title="Go up one level"
            onClick={() => navigate(props.parent)}
          >
            <ArrowUp className="h-4 w-4" /> Up
          </Button>
        )}
      </div>

      {opened && (
        <div className="flex items-center gap-2 border-b px-3 py-1.5 text-xs text-muted-foreground">
          <Check className="h-3.5 w-3.5 shrink-0 text-green-600" />
          <span className="truncate">
            Current project: <span className="font-mono">{opened}</span>
          </span>
        </div>
      )}

      {dirs.length > 5 && (
        <div className="relative px-3 pt-2">
          <Search className="absolute left-5 top-4 h-4 w-4 text-muted-foreground" />
          <Input
            className="pl-8"
            placeholder="Filter folders"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
      )}

      <div className="m-2 flex max-h-64 flex-col gap-0.5 overflow-y-auto rounded-md border p-1">
        {filtered.length === 0 && (
          <div className="px-2 py-3 text-center text-xs text-muted-foreground">
            No subfolders here — open this folder or go up.
          </div>
        )}
        {filtered.map((entry) => (
          <button
            key={entry.path}
            type="button"
            className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-accent disabled:opacity-50"
            disabled={busy}
            title={`Open ${entry.path}`}
            onClick={() => navigate(entry.path)}
          >
            <Folder className="h-4 w-4 shrink-0 text-muted-foreground" />
            <span className="min-w-0 flex-1 truncate">{entry.name}</span>
            <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground/60" />
          </button>
        ))}
      </div>

      {props.error && (
        <div className="mx-2 mb-2 rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-destructive">
          {props.error}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2 border-t px-3 py-2">
        <Button
          type="button"
          size="sm"
          disabled={busy}
          title={current}
          onClick={() => select(current)}
        >
          <FolderOpen className="h-4 w-4" /> Open this folder
        </Button>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={busy}
          onClick={() => invoke("picker_cancel", {})}
        >
          <X className="h-4 w-4" /> Cancel
        </Button>
        {props.truncated && (
          <span className="text-xs text-muted-foreground">Listing truncated</span>
        )}
      </div>
    </div>
  );
}
