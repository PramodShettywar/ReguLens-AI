import { ChevronRight } from "lucide-react";
import { useState } from "react";
import { api, errorText, formatDate, location, saveBlob } from "../lib/api";
import type { Citation, TraceStep } from "../lib/types";
import { Drawer, Notice, OfficialLink, Tag } from "./ui";

/** Inline [E1] markers become buttons that open the cited passage. */
export function CitationMarks({ ids, onOpen }: { ids: string[]; onOpen: (id: string) => void }) {
  return (
    <span className="ml-1 inline-flex gap-1 align-baseline">
      {ids.map((id) => (
        <button key={id} onClick={() => onOpen(id)} aria-label={`Open source ${id}`} className="cursor-pointer rounded bg-brand-soft px-1.5 text-xs font-semibold text-brand hover:bg-brand hover:text-white">
          {id}
        </button>
      ))}
    </span>
  );
}

export function SourceList({ citations, onOpen }: { citations: Citation[]; onOpen: (id: string) => void }) {
  return (
    <ul className="divide-y divide-line">
      {citations.map((c) => (
        <li key={c.id} className="py-2.5 first:pt-0 last:pb-0">
          <div className="flex items-start gap-2">
            <CitationMarks ids={[c.id]} onOpen={onOpen} />
            <div className="min-w-0 flex-1">
              <button className="cursor-pointer text-left text-sm font-medium hover:underline" onClick={() => onOpen(c.id)}>
                {c.title}
              </button>
              <p className="text-xs text-muted">
                {[c.reference_number, `Published ${formatDate(c.publication_date)}`, c.effective_date && `Effective ${formatDate(c.effective_date)}`]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              <p className="truncate text-xs text-muted">{location(c)}</p>
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <OfficialLink href={c.link}>Official document</OfficialLink>
                {!c.is_current && <Tag tone="warn">Superseded</Tag>}
              </div>
            </div>
          </div>
        </li>
      ))}
    </ul>
  );
}

export function CitationDrawer({ citation: c, onClose }: { citation: Citation; onClose: () => void }) {
  return (
    <Drawer title={c.title} onClose={onClose}>
      <div className="mb-3 flex flex-wrap gap-2">
        <Tag tone="brand">Official text</Tag>
        <Tag>{c.doc_type}</Tag>
        <Tag tone={c.is_current ? "good" : "warn"}>{c.is_current ? "Latest indexed version" : "Superseded version"}</Tag>
      </div>
      <p className="text-sm text-muted">{location(c)}</p>
      <blockquote className="official my-4">{c.text}</blockquote>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 border-t border-line pt-4 text-sm">
        <dt className="text-muted">Reference</dt>
        <dd className="break-words">{c.reference_number ?? "Not stated"}</dd>
        <dt className="text-muted">Published</dt>
        <dd>{formatDate(c.publication_date)}</dd>
        <dt className="text-muted">Effective</dt>
        <dd>{formatDate(c.effective_date)}</dd>
      </dl>
      <div className="mt-4 flex flex-wrap gap-4">
        <OfficialLink href={c.link}>Open the cited page</OfficialLink>
        <OfficialLink href={c.source_url}>RBI landing page</OfficialLink>
      </div>
    </Drawer>
  );
}

const AGENTS: Record<string, string> = {
  query_understanding: "Query understanding",
  retrieval: "Regulatory retrieval",
  research: "Regulatory research",
  change_analysis: "Change analysis",
  compliance_analysis: "Compliance analysis",
  verification: "Verification",
  report: "Report generation",
};

export function Trace({ steps, duration, mode }: { steps: TraceStep[]; duration: number; mode: string }) {
  return (
    <details className="group text-sm">
      <summary className="flex cursor-pointer list-none items-center gap-1 text-muted hover:text-ink">
        <ChevronRight size={14} className="transition-transform group-open:rotate-90" aria-hidden />
        Agent trace: {steps.length} steps in {(duration / 1000).toFixed(1)} s · {mode}
      </summary>
      <ol className="mt-2 space-y-1.5 border-l border-line pl-4">
        {steps.map((s, i) => (
          <li key={i} className="flex flex-wrap items-baseline gap-x-2">
            <span className="font-medium">{AGENTS[s.agent] ?? s.agent}</span>
            <span className="text-muted">{s.summary}</span>
            <span className="text-xs text-muted tabular-nums">{s.duration_ms} ms</span>
            {s.status === "error" && <Tag tone="bad">Error</Tag>}
            {s.llm_fallback && <Tag tone="warn">Extractive fallback</Tag>}
          </li>
        ))}
      </ol>
    </details>
  );
}

export function ReportButtons({ kind, sourceId }: { kind: "answer" | "change" | "compliance"; sourceId: string }) {
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const run = async (format: "pdf" | "csv") => {
    setBusy(format);
    setError("");
    try {
      const report = await api.post<{ id: string }>("/reports", { kind, source_id: sourceId, format });
      saveBlob(await api.blob(`/reports/${report.id}/download`), `regulens-${kind}-${report.id.slice(0, 8)}.${format}`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy("");
    }
  };
  return (
    <div className="space-y-2">
      <div className="flex gap-2">
        {(["pdf", "csv"] as const).map((f) => (
          <button key={f} className="btn btn-quiet py-1.5!" disabled={!!busy} onClick={() => run(f)}>
            {busy === f ? "Preparing…" : `Download ${f.toUpperCase()}`}
          </button>
        ))}
      </div>
      {error && <Notice tone="bad">{error}</Notice>}
    </div>
  );
}
