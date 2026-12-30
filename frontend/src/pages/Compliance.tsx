import { CircleAlert, CircleCheck, CircleHelp, Eye, Upload } from "lucide-react";
import { useRef, useState, type DragEvent } from "react";
import { CitationDrawer, CitationMarks, ReportButtons, SourceList, Trace } from "../components/evidence";
import { Empty, Loading, Notice, PageHeader, Tag, type Tone } from "../components/ui";
import { api, errorText, formatDateTime, useApi } from "../lib/api";
import type { Citation, Classification, ComplianceResult, Dashboard } from "../lib/types";

const CLASSES: Record<Classification, { tone: Tone; icon: typeof Eye }> = {
  "Potential gap": { tone: "bad", icon: CircleAlert },
  "Needs human review": { tone: "warn", icon: Eye },
  "Insufficient evidence": { tone: "neutral", icon: CircleHelp },
  "Potentially compliant": { tone: "good", icon: CircleCheck },
};
const ORDER = Object.keys(CLASSES) as Classification[];

export default function Compliance() {
  const facets = useApi<Dashboard>("/dashboard");
  const past = useApi<{ id: string; title: string; created_at: string }[]>("/analyses?kind=compliance");
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [category, setCategory] = useState("");
  const [result, setResult] = useState<ComplianceResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState<Classification | null>(null);
  const [open, setOpen] = useState<Citation | null>(null);

  const show = async (load: () => Promise<ComplianceResult>) => {
    setBusy(true);
    setError("");
    setResult(null);
    setFilter(null);
    try {
      setResult(await load());
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const analyse = async () => {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    if (category) form.append("category", category);
    await show(() => api.upload<ComplianceResult>("/compliance/analyze", form));
    past.reload();
  };
  const drop = (e: DragEvent) => {
    e.preventDefault();
    if (e.dataTransfer.files[0]) setFile(e.dataTransfer.files[0]);
  };
  const findings = result
    ? [...result.findings].filter((f) => !filter || f.classification === filter).sort((a, b) => ORDER.indexOf(a.classification) - ORDER.indexOf(b.classification))
    : [];
  const cite = (id: string) => setOpen(result?.citations.find((c) => c.id === id) ?? null);

  return (
    <>
      <PageHeader title="Compliance analysis">
        Compare a hypothetical policy, SOP or checklist with the indexed regulations. The findings are leads for a human reviewer, not legal
        determinations.
      </PageHeader>
      <section className="card mb-5 p-5">
        <div onDrop={drop} onDragOver={(e) => e.preventDefault()} className="rounded-md border border-dashed border-[#a9b6c9] bg-canvas px-4 py-7 text-center">
          <Upload size={20} className="mx-auto mb-2 text-muted" aria-hidden />
          <input ref={input} type="file" accept=".pdf,.docx,.txt,.md,.html" className="sr-only" id="policy" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
          <label htmlFor="policy" className="cursor-pointer font-medium text-brand underline">
            {file ? file.name : "Choose a policy document"}
          </label>
          <p className="mt-1 text-xs text-muted">or drop it here. PDF, DOCX, HTML, TXT or MD, up to 10 MB. Do not upload confidential documents.</p>
        </div>
        <div className="mt-4 flex flex-wrap items-end justify-between gap-3">
          <label className="text-xs font-medium text-muted">
            Compare against
            <select className="field mt-1" value={category} onChange={(e) => setCategory(e.target.value)}>
              <option value="">All regulations</option>
              {facets.data?.by_category.map((c) => <option key={c.name}>{c.name}</option>)}
            </select>
          </label>
          <button className="btn btn-primary" disabled={!file || busy} onClick={analyse}>
            Analyse policy
          </button>
        </div>
      </section>
      {error && <Notice tone="bad">{error}</Notice>}
      {busy && <Loading label="Extracting statements and comparing them with regulations" />}
      {!result && !busy && !!past.data?.length && (
        <section>
          <h2 className="mb-2 font-semibold">Previous analyses</h2>
          <ul className="card divide-y divide-line">
            {past.data.map((p) => (
              <li key={p.id}>
                <button className="flex w-full cursor-pointer justify-between gap-4 px-5 py-3 text-left text-sm hover:bg-canvas" onClick={() => show(() => api.get<ComplianceResult>(`/analyses/${p.id}`))}>
                  <span className="min-w-0 truncate font-medium">{p.title}</span>
                  <span className="shrink-0 text-muted">{formatDateTime(p.created_at)}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {result && (
        <div className="space-y-5">
          <section className="card p-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="font-semibold">{result.policy.title}</h2>
                <p className="text-sm text-muted">{result.mode}</p>
              </div>
              <ReportButtons kind="compliance" sourceId={result.analysis_id} />
            </div>
            <div className="mt-4 grid grid-cols-2 gap-2 lg:grid-cols-4">
              {ORDER.map((c) => {
                const { icon: Icon, tone } = CLASSES[c];
                return (
                  <button key={c} aria-pressed={filter === c} onClick={() => setFilter(filter === c ? null : c)} className={`cursor-pointer rounded-md border px-4 py-3 text-left ${filter === c ? "border-brand ring-1 ring-brand" : "border-line hover:bg-canvas"}`}>
                    <span className="block text-2xl font-semibold">{result.counts[c]}</span>
                    <Tag tone={tone}>
                      <Icon size={12} aria-hidden /> {c}
                    </Tag>
                  </button>
                );
              })}
            </div>
            <div className="mt-4 space-y-2">
              {result.security_flags.length > 0 && (
                <Notice tone="bad">
                  <p className="font-medium">Possible prompt injection excluded from the analysis</p>
                  <ul className="list-disc pl-5">
                    {result.security_flags.map((f, i) => (
                      <li key={i}>“{f}”</li>
                    ))}
                  </ul>
                </Notice>
              )}
              {[...result.warnings, ...result.caveats].map((c) => (
                <Notice key={c} tone="warn">
                  {c}
                </Notice>
              ))}
            </div>
          </section>
          {findings.length ? (
            <ul className="space-y-3">
              {findings.map((f, i) => {
                const { icon: Icon, tone } = CLASSES[f.classification];
                return (
                  <li key={i} className="card p-5">
                    <div className="mb-3 flex flex-wrap items-center gap-2">
                      <Tag tone={tone}>
                        <Icon size={12} aria-hidden /> {f.classification}
                      </Tag>
                      <span className="text-xs text-muted">
                        {f.section}
                        {f.method === "llm" ? " · AI-generated assessment" : " · Rule-based assessment"}
                      </span>
                    </div>
                    <div className="grid gap-4 md:grid-cols-2">
                      <div>
                        <h3 className="mb-1 text-xs text-muted">Policy statement</h3>
                        <p className={f.statement ? "text-[15px]" : "text-sm text-muted italic"}>{f.statement || "Not addressed in the uploaded policy"}</p>
                      </div>
                      <div>
                        <h3 className="mb-1 text-xs text-muted">Closest official provision</h3>
                        {f.provision ? (
                          <p className="official">
                            {f.provision}
                            <CitationMarks ids={f.citations} onOpen={cite} />
                          </p>
                        ) : (
                          <p className="text-sm text-muted italic">None found</p>
                        )}
                      </div>
                    </div>
                    <p className="mt-3 border-t border-line pt-3 text-sm">
                      {f.explanation} <span className="text-muted">{f.review}</span>
                    </p>
                  </li>
                );
              })}
            </ul>
          ) : (
            <Empty title="No findings to show" />
          )}
          {result.citations.length > 0 && (
            <details className="card p-5">
              <summary className="cursor-pointer font-semibold">Official sources ({result.citations.length})</summary>
              <div className="mt-4">
                <SourceList citations={result.citations} onOpen={cite} />
              </div>
            </details>
          )}
          <Trace steps={result.trace} duration={result.duration_ms} mode={result.mode} />
        </div>
      )}
      {open && <CitationDrawer citation={open} onClose={() => setOpen(null)} />}
    </>
  );
}
