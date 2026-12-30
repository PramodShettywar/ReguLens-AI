import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChangeList } from "../components/ChangeList";
import { ReportButtons, Trace } from "../components/evidence";
import { Empty, Loading, Notice, OfficialLink, PageHeader, Tag } from "../components/ui";
import { api, errorText, formatDate, useApi } from "../lib/api";
import type { Change, ChangeResult, Doc } from "../lib/types";

interface Family {
  family_key: string;
  title: string;
  category: string;
  versions: Doc[];
}

const PAGE = 25;

export default function Changes() {
  const [params, setParams] = useSearchParams();
  const families = useApi<Family[]>("/changes/families");
  const [result, setResult] = useState<ChangeResult | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [filter, setFilter] = useState<"all" | "signals" | Change["type"]>("all");
  const [shown, setShown] = useState(PAGE);
  const oldId = params.get("old") ?? "";
  const newId = params.get("new") ?? "";
  const family = families.data?.find((f) => f.versions.some((v) => v.id === newId));

  useEffect(() => {
    if (!oldId || !newId) return;
    let live = true;
    setBusy(true);
    setError("");
    setResult(null);
    setShown(PAGE);
    api
      .post<ChangeResult>("/changes/compare", { old_id: oldId, new_id: newId })
      .then((r) => live && setResult(r))
      .catch((e) => live && setError(errorText(e)))
      .finally(() => live && setBusy(false));
    return () => {
      live = false;
    };
  }, [oldId, newId]);

  const choose = (f?: Family) => {
    const v = f?.versions;
    setParams(v ? { old: v[v.length - 2].id, new: v[v.length - 1].id } : {});
  };
  const comparison = result?.comparison;
  const visible = comparison?.changes.filter((c) => filter === "all" || (filter === "signals" ? c.signals.length > 0 : c.type === filter)) ?? [];
  const versionSelect = (label: string, key: "old" | "new", value: string) => (
    <label className="text-xs font-medium text-muted">
      {label}
      <select className="field mt-1" value={value} onChange={(e) => setParams({ old: oldId, new: newId, [key]: e.target.value })}>
        {family?.versions.map((v) => (
          <option key={v.id} value={v.id} disabled={v.id === (key === "old" ? newId : oldId)}>
            v{v.version_number}, {formatDate(v.publication_date)}
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <>
      <PageHeader title="Change intelligence">Compare two versions of a regulation clause by clause. The differences are computed from the texts themselves.</PageHeader>
      {families.loading && <Loading />}
      {families.error && <Notice tone="bad">{families.error}</Notice>}
      {families.data && !families.data.length && <Empty title="Nothing to compare yet">At least two versions of the same regulation must be indexed.</Empty>}
      {!!families.data?.length && (
        <div className="card mb-5 grid gap-3 p-4 md:grid-cols-[2fr_1fr_1fr]">
          <label className="text-xs font-medium text-muted">
            Regulation
            <select className="field mt-1" value={family?.family_key ?? ""} onChange={(e) => choose(families.data!.find((f) => f.family_key === e.target.value))}>
              <option value="">Choose a regulation</option>
              {families.data.map((f) => (
                <option key={f.family_key} value={f.family_key}>
                  {f.title}
                </option>
              ))}
            </select>
          </label>
          {family && versionSelect("Previous version", "old", oldId)}
          {family && versionSelect("Updated version", "new", newId)}
        </div>
      )}
      {busy && <Loading label="Comparing clauses" />}
      {error && <Notice tone="bad">{error}</Notice>}
      {result && comparison && (
        <div className="space-y-5">
          <section className="card p-5">
            <div className="grid gap-4 md:grid-cols-2">
              {([["Previous", comparison.old_document], ["Updated", comparison.new_document]] as const).map(([label, d]) => (
                <div key={label}>
                  <p className="text-xs text-muted">{label}</p>
                  <p className="font-medium">{d.title}</p>
                  <p className="text-sm text-muted">Published {formatDate(d.publication_date)}</p>
                  <OfficialLink href={d.source_url} />
                </div>
              ))}
            </div>
            <dl className="mt-5 flex flex-wrap gap-x-10 gap-y-3 border-t border-line pt-4">
              {(["modified", "added", "deleted", "unchanged"] as const).map((k) => (
                <div key={k}>
                  <dt className="text-sm text-muted capitalize">{k}</dt>
                  <dd className="text-2xl font-semibold">{comparison.counts[k]}</dd>
                </div>
              ))}
            </dl>
            {result.caveats.map((c) => (
              <div key={c} className="mt-4">
                <Notice tone="warn">{c}</Notice>
              </div>
            ))}
          </section>

          <section className="card p-5">
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <h2 className="font-semibold">Most material changes</h2>
              <Tag tone={result.interpretation.generated_by_llm ? "brand" : "neutral"}>
                {result.interpretation.generated_by_llm ? "AI-generated interpretation" : "Rule-based ranking, no LLM"}
              </Tag>
            </div>
            <ul className="list-disc space-y-2 pl-5 text-sm">
              {result.interpretation.claims.map((c, i) => (
                <li key={i}>
                  {c.text} <span className="text-xs text-muted">[{c.citations.join(", ")}]</span>
                </li>
              ))}
            </ul>
            {comparison.impacted_functions.length > 0 && (
              <div className="mt-5 border-t border-line pt-4">
                <h3 className="text-sm font-semibold">Potentially impacted functions</h3>
                <p className="mb-2 text-xs text-muted">Keyword heuristic, for triage only</p>
                <div className="flex flex-wrap gap-2">
                  {comparison.impacted_functions.slice(0, 8).map((f) => (
                    <Tag key={f.name}>
                      {f.name}: {f.changes}
                    </Tag>
                  ))}
                </div>
              </div>
            )}
          </section>

          <section>
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <h2 className="font-semibold">Text changes</h2>
              <div className="flex flex-wrap gap-2">
                <select aria-label="Filter changes" className="field w-auto! py-1.5!" value={filter} onChange={(e) => { setFilter(e.target.value as typeof filter); setShown(PAGE); }}>
                  <option value="all">All changes</option>
                  <option value="signals">With requirement indicators</option>
                  <option value="modified">Modified</option>
                  <option value="added">Added</option>
                  <option value="deleted">Deleted</option>
                </select>
                <ReportButtons kind="change" sourceId={result.analysis_id} />
              </div>
            </div>
            {visible.length ? <ChangeList changes={visible.slice(0, shown)} /> : <Empty title="No changes of this kind" />}
            {visible.length > shown && (
              <button className="btn btn-quiet mt-4" onClick={() => setShown(shown + PAGE)}>
                Show more ({visible.length - shown} left)
              </button>
            )}
          </section>
          <Trace steps={result.trace} duration={result.duration_ms} mode={result.mode} />
        </div>
      )}
    </>
  );
}
