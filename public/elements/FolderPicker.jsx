import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ArrowRight,
  ArrowUp,
  Check,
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
  const [error, setError] = useState("");

  const filtered = dirs.filter((entry) =>
    String(entry.name || "")
      .toLowerCase()
      .includes(query.toLowerCase())
  );

  const invoke = async (name, payload) => {
    setBusy(true);
    setError("");
    try {
      await callAction({ name, payload });
    } catch (err) {
      setError(String(err));
    } finally {
      setBusy(false);
    }
  };

  const select = (path) => invoke("picker_open", { path });
  const navigate = (path) => invoke("picker_nav", { path });

  return (
    <div className="w-full rounded-lg border bg-card p-4 text-sm shadow-sm">
      <div className="mb-3 flex items-center gap-2 border-b pb-3">
        <FolderOpen className="h-5 w-5 text-primary" />
        <div className="min-w-0 flex-1">
          <div className="font-medium">Open project</div>
          <div className="break-all font-mono text-xs text-muted-foreground">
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

      {opened === current ? (
        <div className="mb-3 flex items-center gap-2 rounded-md border border-green-500/40 bg-green-500/10 px-3 py-2 text-green-700 dark:text-green-300">
          <Check className="h-4 w-4 shrink-0" />
          <span className="break-all">
            Project opened: <span className="font-mono">{opened}</span>
          </span>
        </div>
      ) : opened ? (
        <div className="mb-3 rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground">
          Current project: <span className="font-mono">{opened}</span> — click a
          folder to switch
        </div>
      ) : (
        <div className="mb-3 rounded-md bg-muted px-3 py-2 text-xs text-muted-foreground">
          No project selected — the server cwd is used until you pick a folder.
        </div>
      )}

      {dirs.length > 5 && (
        <div className="relative mb-2">
          <Search className="absolute left-2 top-2 h-4 w-4 text-muted-foreground" />
          <Input
            className="pl-8"
            placeholder="Filter folders"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
      )}

      <div className="flex max-h-64 flex-col gap-1 overflow-y-auto rounded-md border p-1">
        {filtered.length === 0 && (
          <div className="px-2 py-3 text-center text-xs text-muted-foreground">
            No subfolders here — select this folder or go up.
          </div>
        )}
        {filtered.map((entry) => (
          <div
            key={entry.path}
            className="flex items-center gap-1 rounded-md px-1 hover:bg-accent"
          >
            <button
              type="button"
              className="flex min-w-0 flex-1 items-center gap-2 py-1 text-left"
              disabled={busy}
              title={`Select ${entry.path}`}
              onClick={() => select(entry.path)}
            >
              <Folder className="h-4 w-4 shrink-0 text-muted-foreground" />
              <span className="truncate">{entry.name}</span>
            </button>
            <Button
              type="button"
              variant="ghost"
              size="icon"
              disabled={busy}
              title={`Browse into ${entry.path}`}
              onClick={() => navigate(entry.path)}
            >
              <ArrowRight className="h-4 w-4" />
            </Button>
          </div>
        ))}
      </div>

      {error && <div className="mt-2 text-xs text-destructive">{error}</div>}

      <div className="mt-3 flex flex-wrap items-center gap-2 border-t pt-3">
        <Button type="button" size="sm" disabled={busy} onClick={() => select(current)}>
          <FolderOpen className="h-4 w-4" /> Select this folder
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
          <span className="text-xs text-muted-foreground">
            Listing truncated
          </span>
        )}
      </div>
    </div>
  );
}
