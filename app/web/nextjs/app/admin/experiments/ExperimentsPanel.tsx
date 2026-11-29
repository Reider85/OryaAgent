'use client';

import { useCallback, useEffect, useState } from 'react';

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

interface Variant {
  name: string;
  weight: number;
  model?: string | null;
  provider?: string | null;
  prompt_version?: string | null;
}

interface Experiment {
  experiment_id: string;
  name: string;
  description: string;
  enabled: boolean;
  sticky_salt: string;
  variants: Variant[];
  sequential_config: Record<string, number>;
  metrics?: DailyMetric[];
  verdict?: { verdict: string; p_value: number | null; alpha: number };
}

interface DailyMetric {
  variant: string;
  day: string;
  sessions: number;
  successes: number;
  avg_cost_usd: number;
  avg_steps: number;
  avg_satisfaction: number | null;
  feedback_count: number;
}

const emptyVariant = (): Variant => ({
  name: 'a',
  weight: 1,
  model: '',
  provider: '',
  prompt_version: '',
});

export function ExperimentsPanel() {
  const [experiments, setExperiments] = useState<Experiment[]>([]);
  const [selectedId, setSelectedId] = useState('');
  const [selected, setSelected] = useState<Experiment | null>(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [draft, setDraft] = useState({
    experiment_id: '',
    name: '',
    description: '',
    enabled: true,
    sticky_salt: '',
    variants: [emptyVariant()] as Variant[],
    alpha: 0.05,
    min_samples: 30,
  });

  const load = useCallback(async () => {
    setError('');
    try {
      const response = await fetch(`${API_URL}/experiments`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      setExperiments(data.items || []);
    } catch (err) {
      setError(`Failed to load experiments: ${String(err)}`);
    }
  }, []);

  const loadDetail = useCallback(async (id: string) => {
    setSelectedId(id);
    setError('');
    try {
      const response = await fetch(`${API_URL}/experiments/${encodeURIComponent(id)}`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      setSelected(await response.json());
    } catch (err) {
      setSelected(null);
      setError(`Failed to load experiment: ${String(err)}`);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const updateVariant = (index: number, patch: Partial<Variant>) => {
    setDraft((current) => ({
      ...current,
      variants: current.variants.map((variant, i) =>
        i === index ? { ...variant, ...patch } : variant,
      ),
    }));
  };

  const save = async () => {
    if (!draft.experiment_id || draft.variants.length < 2) {
      setError('An id and at least two variants are required');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const response = await fetch(`${API_URL}/experiments`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          experiment_id: draft.experiment_id,
          name: draft.name,
          description: draft.description,
          enabled: draft.enabled,
          sticky_salt: draft.sticky_salt,
          variants: draft.variants,
          sequential_config: {
            alpha: draft.alpha,
            min_samples: draft.min_samples,
          },
        }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      await load();
      await loadDetail(draft.experiment_id);
    } catch (err) {
      setError(`Failed to save experiment: ${String(err)}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="max-w-6xl mx-auto p-8 space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-2xl font-bold text-gray-900">A/B Experiments</h1>
          <p className="text-sm text-gray-600">
            Sticky variants, daily per-variant metrics and sequential verdicts (P-07)
          </p>
        </div>
        <button
          onClick={() => void load()}
          className="px-4 py-2 bg-gray-200 text-gray-800 rounded hover:bg-gray-300"
        >
          Refresh
        </button>
      </div>

      {error && (
        <div className="p-3 bg-red-50 border border-red-200 text-red-700 rounded">
          {error}
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <section className="bg-white p-6 rounded-lg shadow space-y-4">
          <h2 className="text-lg font-semibold">Experiments</h2>
          {experiments.length === 0 ? (
            <p className="text-sm text-gray-500">No experiments configured.</p>
          ) : (
            <ul className="divide-y">
              {experiments.map((experiment) => (
                <li key={experiment.experiment_id} className="py-2">
                  <button
                    className={`text-left w-full ${
                      selectedId === experiment.experiment_id
                        ? 'text-blue-700 font-semibold'
                        : 'text-gray-800'
                    }`}
                    onClick={() => void loadDetail(experiment.experiment_id)}
                  >
                    {experiment.experiment_id}
                    <span className="text-xs text-gray-500 ml-2">
                      {experiment.enabled ? 'enabled' : 'disabled'} ·{' '}
                      {experiment.variants.length} variants
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}

          <div className="border-t pt-4 space-y-3">
            <h3 className="font-semibold">Create / update</h3>
            <input
              className="w-full border rounded px-3 py-2"
              placeholder="experiment_id"
              value={draft.experiment_id}
              onChange={(e) =>
                setDraft({ ...draft, experiment_id: e.target.value })
              }
            />
            <input
              className="w-full border rounded px-3 py-2"
              placeholder="Name"
              value={draft.name}
              onChange={(e) => setDraft({ ...draft, name: e.target.value })}
            />
            <input
              className="w-full border rounded px-3 py-2"
              placeholder="Description"
              value={draft.description}
              onChange={(e) =>
                setDraft({ ...draft, description: e.target.value })
              }
            />
            <input
              className="w-full border rounded px-3 py-2"
              placeholder="Sticky salt"
              value={draft.sticky_salt}
              onChange={(e) =>
                setDraft({ ...draft, sticky_salt: e.target.value })
              }
            />
            <label className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={draft.enabled}
                onChange={(e) =>
                  setDraft({ ...draft, enabled: e.target.checked })
                }
              />
              Enabled
            </label>

            {draft.variants.map((variant, index) => (
              <div key={index} className="border rounded p-3 space-y-2">
                <div className="flex gap-2">
                  <input
                    className="border rounded px-2 py-1 w-1/3"
                    placeholder="name"
                    value={variant.name}
                    onChange={(e) => updateVariant(index, { name: e.target.value })}
                  />
                  <input
                    className="border rounded px-2 py-1 w-1/3"
                    type="number"
                    step="0.1"
                    min="0"
                    placeholder="weight"
                    value={variant.weight}
                    onChange={(e) =>
                      updateVariant(index, { weight: Number(e.target.value) })
                    }
                  />
                </div>
                <input
                  className="w-full border rounded px-2 py-1"
                  placeholder="model alias (optional)"
                  value={variant.model || ''}
                  onChange={(e) => updateVariant(index, { model: e.target.value })}
                />
                <input
                  className="w-full border rounded px-2 py-1"
                  placeholder="provider (optional)"
                  value={variant.provider || ''}
                  onChange={(e) =>
                    updateVariant(index, { provider: e.target.value })
                  }
                />
                <input
                  className="w-full border rounded px-2 py-1"
                  placeholder="prompt version (optional)"
                  value={variant.prompt_version || ''}
                  onChange={(e) =>
                    updateVariant(index, { prompt_version: e.target.value })
                  }
                />
              </div>
            ))}
            <button
              className="text-sm text-blue-700"
              onClick={() =>
                setDraft({
                  ...draft,
                  variants: [...draft.variants, emptyVariant()],
                })
              }
            >
              + Variant
            </button>
            <div className="flex gap-2">
              <label className="text-sm">
                alpha{' '}
                <input
                  className="border rounded px-2 py-1 w-20"
                  type="number"
                  step="0.01"
                  min="0.01"
                  max="0.5"
                  value={draft.alpha}
                  onChange={(e) =>
                    setDraft({ ...draft, alpha: Number(e.target.value) })
                  }
                />
              </label>
              <label className="text-sm">
                min samples{' '}
                <input
                  className="border rounded px-2 py-1 w-24"
                  type="number"
                  min="2"
                  value={draft.min_samples}
                  onChange={(e) =>
                    setDraft({ ...draft, min_samples: Number(e.target.value) })
                  }
                />
              </label>
            </div>
            <button
              onClick={() => void save()}
              disabled={saving}
              className="px-4 py-2 bg-blue-600 text-white rounded hover:bg-blue-700 disabled:opacity-50"
            >
              {saving ? 'Saving…' : 'Save experiment'}
            </button>
          </div>
        </section>

        <section className="bg-white p-6 rounded-lg shadow space-y-4">
          <h2 className="text-lg font-semibold">
            Detail {selected ? `· ${selected.experiment_id}` : ''}
          </h2>
          {!selected ? (
            <p className="text-sm text-gray-500">Select an experiment.</p>
          ) : (
            <>
              <div className="p-3 bg-gray-50 rounded">
                <div className="text-sm">
                  Verdict:{' '}
                  <span className="font-semibold">
                    {selected.verdict?.verdict || 'inconclusive'}
                  </span>
                  {selected.verdict?.p_value != null && (
                    <span className="text-gray-600 ml-2">
                      p={selected.verdict.p_value.toFixed(4)}
                    </span>
                  )}
                </div>
                <div className="text-xs text-gray-500">
                  alpha={selected.verdict?.alpha} · variants:{' '}
                  {selected.variants.map((v) => v.name).join(', ')}
                </div>
              </div>
              {selected.metrics && selected.metrics.length > 0 ? (
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-gray-600 border-b">
                      <th className="py-1">Day</th>
                      <th>Variant</th>
                      <th>Success</th>
                      <th>Avg cost</th>
                      <th>Avg steps</th>
                      <th>Satisfaction</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selected.metrics.map((metric, index) => (
                      <tr key={index} className="border-b">
                        <td className="py-1">{metric.day}</td>
                        <td>{metric.variant}</td>
                        <td>
                          {metric.sessions
                            ? `${((metric.successes / metric.sessions) * 100).toFixed(1)}%`
                            : '—'}
                        </td>
                        <td>${metric.avg_cost_usd.toFixed(4)}</td>
                        <td>{metric.avg_steps.toFixed(1)}</td>
                        <td>
                          {metric.avg_satisfaction == null
                            ? '—'
                            : metric.avg_satisfaction.toFixed(2)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="text-sm text-gray-500">No metrics yet.</p>
              )}
            </>
          )}
        </section>
      </div>
    </div>
  );
}

export default ExperimentsPanel;
