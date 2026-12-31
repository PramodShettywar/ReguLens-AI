import { ArrowRight } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { RankedBars, YearColumns } from "../components/Charts";
import { Empty, Loading, Notice, PageHeader, Tag } from "../components/ui";
import { formatDate, formatDateTime, useApi } from "../lib/api";
import type { Dashboard } from "../lib/types";

function Panel({ title, note, children, className = "" }: { title: string; note?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`card p-5 ${className}`}>
      <h2 className="font-semibold">{title}</h2>
      {note && <p className="text-xs text-muted">{note}</p>}
      <div className="mt-4">{children}</div>
    </section>
  );
}

export default function DashboardPage() {
  const { data, error, loading } = useApi<Dashboard>("/dashboard");
  if (loading) return <Loading label="Loading dashboard" />;
  if (error || !data) return <Notice tone="bad">{error}</Notice>;
  const t = data.totals;
  if (!t.documents)
    return (
      <>
        <PageHeader title="Executive dashboard" />
        <Empty title="No regulations are indexed yet">
          Load the official RBI documents from <Link className="text-brand underline" to="/settings">Settings</Link>.
        </Empty>
      </>
    );
  const stats: [string, number, string][] = [
    ["Documents indexed", t.documents, `${t.current} latest, ${t.documents - t.current} superseded`],
    ["Searchable passages", t.passages, t.pages ? `including ${t.pages} PDF pages` : `across ${data.by_category.length} topics`],
    ["Version pairs", t.version_pairs, "ready to compare"],
    ["Questions asked", t.questions, "in your workspace"],
  ];
  return (
    <>
      <PageHeader title="Executive dashboard">
        {data.last_ingestion
          ? `Official RBI documents, last ingested ${formatDateTime(data.last_ingestion.started_at)}.`
          : "Official RBI documents currently in the index."}
      </PageHeader>
      <dl className="card mb-5 grid grid-cols-2 divide-line lg:grid-cols-4 lg:divide-x">
        {stats.map(([label, value, note]) => (
          <div key={label} className="px-5 py-4">
            <dt className="text-sm text-muted">{label}</dt>
            <dd className="mt-1 text-3xl font-semibold">{value.toLocaleString("en-IN")}</dd>
            <dd className="text-xs text-muted">{note}</dd>
          </div>
        ))}
      </dl>
      <div className="grid gap-5 lg:grid-cols-2">
        <Panel title="Regulations by category" note="Number of documents">
          <RankedBars data={data.by_category} unit="documents" />
        </Panel>
        <Panel title="Topic distribution" note="Number of searchable passages per topic">
          <RankedBars data={data.passages_by_category} unit="passages" />
        </Panel>
        <Panel title="Documents by publication year">
          <YearColumns data={data.by_year} unit="documents" />
        </Panel>
        <Panel title="Document types" note="Number of documents">
          <RankedBars data={data.by_type} unit="documents" />
        </Panel>
        <Panel title="Recently published">
          <ul className="divide-y divide-line">
            {data.recent.map((d) => (
              <li key={d.id} className="py-2.5 first:pt-0">
                <Link to={`/explorer?doc=${d.id}`} className="text-sm font-medium hover:underline">
                  {d.title}
                </Link>
                <p className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-muted">
                  {formatDate(d.publication_date)} · {d.doc_type}
                  {!d.is_current && <Tag tone="warn">Superseded</Tag>}
                </p>
              </li>
            ))}
          </ul>
        </Panel>
        <Panel title="Regulatory changes" note="Consecutive versions available for comparison">
          {data.changes.length ? (
            <ul className="divide-y divide-line">
              {data.changes.map((c) => (
                <li key={c.new.id} className="py-2.5 first:pt-0">
                  <Link to={`/changes?old=${c.old.id}&new=${c.new.id}`} className="group flex items-start justify-between gap-3 text-sm font-medium">
                    <span className="group-hover:underline">{c.new.title}</span>
                    <ArrowRight size={16} className="mt-0.5 shrink-0 text-brand" aria-hidden />
                  </Link>
                  <p className="text-xs text-muted">
                    {formatDate(c.old.publication_date)} to {formatDate(c.new.publication_date)}
                  </p>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted">No document has a second indexed version yet.</p>
          )}
        </Panel>
      </div>
    </>
  );
}
