import { useEffect, useState, type ReactNode } from "react";
import { Loading, Notice, PageHeader, Tag, type Tone } from "../components/ui";
import { api, apiKey, errorText, formatDateTime, useApi } from "../lib/api";
import type { AppSettings, IngestionRun } from "../lib/types";

const NAMES: Record<string, string> = {
  demo: "Demo mode (no LLM)",
  openai: "OpenAI",
  anthropic: "Anthropic",
  google: "Google Gemini",
  ollama: "Ollama (local)",
};
const RUN_TONE: Record<string, Tone> = { completed: "good", partial: "warn", failed: "bad", running: "brand", interrupted: "warn" };

function Section({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="card grid gap-4 p-5 md:grid-cols-[220px_1fr]">
      <div>
        <h2 className="font-semibold">{title}</h2>
        {note && <p className="mt-1 text-sm text-muted">{note}</p>}
      </div>
      <div className="min-w-0 space-y-4">{children}</div>
    </section>
  );
}

export default function SettingsPage({ onSaved }: { onSaved: () => void }) {
  const loaded = useApi<AppSettings>("/settings");
  const runs = useApi<{ sources: number; runs: IngestionRun[] }>("/ingestion/runs");
  const [form, setForm] = useState<AppSettings | null>(null);
  const [key, setKey] = useState(apiKey.get());
  const [message, setMessage] = useState<{ tone: Tone; text: string } | null>(null);
  useEffect(() => {
    void setForm(loaded.data);
  }, [loaded.data]);

  const latest = runs.data?.runs[0];
  const running = latest?.status === "running";
  const reloadRuns = runs.reload;
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(reloadRuns, 3000);
    return () => clearInterval(timer);
  }, [running, reloadRuns]);

  const saveKey = () => {
    apiKey.set(key.trim());
    loaded.reload();
    runs.reload();
    onSaved();
  };
  const save = async () => {
    if (!form) return;
    try {
      setForm(await api.put<AppSettings>("/settings", { llm: { provider: form.llm.provider, model: form.llm.model }, retrieval: form.retrieval }));
      setMessage({ tone: "good", text: "Settings saved." });
      onSaved();
    } catch (e) {
      setMessage({ tone: "bad", text: errorText(e) });
    }
  };
  const ingest = async (offline: boolean) => {
    setMessage(null);
    try {
      await api.post("/ingestion/run", { offline });
      runs.reload();
    } catch (e) {
      setMessage({ tone: "bad", text: errorText(e) });
    }
  };
  const admin = form?.user.role === "admin";
  const provider = form?.providers.find((p) => p.provider === form.llm.provider);
  const retrieval = (changes: Partial<AppSettings["retrieval"]>) => form && setForm({ ...form, retrieval: { ...form.retrieval, ...changes } });

  return (
    <>
      <PageHeader title="Settings">
        {form ? `Signed in as ${form.user.name} (${form.user.role}).` : "Model, retrieval and ingestion configuration."}
      </PageHeader>
      <div className="space-y-5">
        {message && <Notice tone={message.tone}>{message.text}</Notice>}
        {loaded.loading && !form && <Loading />}
        {loaded.error && <Notice tone="bad">{loaded.error}</Notice>}
        {form && (
          <>
            <Section title="Language model" note="API keys are read from the server environment and are never shown or stored here.">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="text-xs font-medium text-muted">
                  Provider
                  <select className="field mt-1" disabled={!admin} value={form.llm.provider} onChange={(e) => setForm({ ...form, llm: { ...form.llm, provider: e.target.value, model: "" } })}>
                    {form.providers.map((p) => (
                      <option key={p.provider} value={p.provider} disabled={!p.configured}>
                        {NAMES[p.provider]}
                        {p.configured ? "" : " (key not set)"}
                      </option>
                    ))}
                  </select>
                </label>
                {form.llm.provider !== "demo" && (
                  <label className="text-xs font-medium text-muted">
                    Model
                    <input className="field mt-1" disabled={!admin} value={form.llm.model} placeholder={provider?.default_model} onChange={(e) => setForm({ ...form, llm: { ...form.llm, model: e.target.value } })} />
                  </label>
                )}
              </div>
              {form.llm.provider === "demo" && <Notice>Demo mode selects and quotes provisions verbatim. It does not generate text and is not an LLM.</Notice>}
            </Section>
            <Section title="Retrieval" note={`Embeddings: ${form.embedding_model}. Reranker: ${form.reranker.active}.`}>
              {form.reranker.error && <Notice tone="warn">The cross-encoder could not be loaded, so the feature-based reranker is active.</Notice>}
              <div className="grid gap-3 sm:grid-cols-3">
                <label className="text-xs font-medium text-muted">
                  Search mode
                  <select className="field mt-1" disabled={!admin} value={form.retrieval.mode} onChange={(e) => retrieval({ mode: e.target.value as "hybrid" })}>
                    <option value="hybrid">Hybrid</option>
                    <option value="dense">Semantic only</option>
                    <option value="keyword">Keyword only</option>
                  </select>
                </label>
                <label className="text-xs font-medium text-muted">
                  Passages per answer
                  <input type="number" min={1} max={20} className="field mt-1" disabled={!admin} value={form.retrieval.top_k} onChange={(e) => retrieval({ top_k: Number(e.target.value) })} />
                </label>
                <label className="text-xs font-medium text-muted">
                  Candidates to rerank
                  <input type="number" min={10} max={100} className="field mt-1" disabled={!admin} value={form.retrieval.candidates} onChange={(e) => retrieval({ candidates: Number(e.target.value) })} />
                </label>
              </div>
              <label className="block text-xs font-medium text-muted">
                Semantic weight in hybrid search: {form.retrieval.dense_weight.toFixed(2)}
                <input type="range" min={0} max={1} step={0.05} disabled={!admin || form.retrieval.mode !== "hybrid"} className="mt-1 block w-full accent-brand" value={form.retrieval.dense_weight} onChange={(e) => retrieval({ dense_weight: Number(e.target.value) })} />
              </label>
              <label className="flex items-center gap-2 text-sm">
                <input type="checkbox" className="accent-brand" disabled={!admin} checked={form.retrieval.rerank} onChange={(e) => retrieval({ rerank: e.target.checked })} /> Rerank candidates
              </label>
              {admin ? (
                <button className="btn btn-primary" onClick={save}>
                  Save settings
                </button>
              ) : (
                <Notice>Only administrators can change settings.</Notice>
              )}
            </Section>
          </>
        )}
        <Section title="Document ingestion" note={runs.data ? `${runs.data.sources} curated official sources. Unchanged documents are skipped.` : undefined}>
          {runs.error && <Notice tone="bad">{runs.error}</Notice>}
          {admin && (
            <>
              <div className="flex flex-wrap gap-2">
                <button className="btn btn-primary" disabled={running} onClick={() => ingest(true)}>
                  {running ? "Ingestion running…" : "Load saved copies"}
                </button>
                <button className="btn btn-quiet" disabled={running} onClick={() => ingest(false)}>
                  Check rbi.org.in
                </button>
              </div>
              <Notice>
                Saved copies are read from data/archive without using the network. rbi.org.in may refuse automated visits. A check stops at the first refusal, and pages saved from your own browser can be imported instead.
              </Notice>
            </>
          )}
          {latest ? (
            <div>
              <p className="flex flex-wrap items-center gap-2 text-sm">
                <Tag tone={RUN_TONE[latest.status] ?? "neutral"}>{latest.status}</Tag>
                {formatDateTime(latest.started_at)} ·{" "}
                {Object.entries(latest.counts)
                  .map(([k, v]) => `${v} ${k.replace("_", " ")}`)
                  .join(", ")}
              </p>
              <ul className="mt-3 max-h-80 divide-y divide-line overflow-y-auto rounded-md border border-line">
                {latest.items.map((i) => (
                  <li key={i.url} className="flex items-start gap-3 px-3 py-2 text-sm">
                    <Tag tone={i.status === "failed" ? "bad" : i.status === "unchanged" ? "neutral" : "good"}>{i.status.replace("_", " ")}</Tag>
                    <span className="min-w-0 break-words">{i.title ?? `${i.url}: ${i.error}`}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            runs.data && <p className="text-sm text-muted">No ingestion run has been recorded.</p>
          )}
        </Section>
        <Section title="Access key" note="Needed only when the server has REGULENS_API_KEYS set. Kept for this browser tab.">
          <div className="flex gap-2">
            <input type="password" autoComplete="off" aria-label="API key" className="field" value={key} onChange={(e) => setKey(e.target.value)} />
            <button className="btn btn-quiet shrink-0" onClick={saveKey}>
              Use key
            </button>
          </div>
        </Section>
      </div>
    </>
  );
}
