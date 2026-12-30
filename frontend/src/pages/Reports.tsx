import { Download } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ReportButtons } from "../components/evidence";
import { Empty, Loading, Notice, PageHeader, Tag } from "../components/ui";
import { api, errorText, formatDateTime, saveBlob, useApi } from "../lib/api";
import type { ReportRow } from "../lib/types";

interface AnalysisRow {
  id: string;
  kind: "change" | "compliance";
  title: string;
  created_at: string;
}

const KIND: Record<string, string> = { answer: "Answer", change: "Change report", compliance: "Gap analysis" };

export default function Reports() {
  const reports = useApi<ReportRow[]>("/reports");
  const analyses = useApi<AnalysisRow[]>("/analyses");
  const [error, setError] = useState("");
  const download = async (r: ReportRow) => {
    setError("");
    try {
      saveBlob(await api.blob(`/reports/${r.id}/download`), `regulens-${r.kind}-${r.id.slice(0, 8)}.${r.format}`);
    } catch (e) {
      setError(errorText(e));
    }
  };
  return (
    <>
      <PageHeader
        title="Reports"
        actions={
          <button className="btn btn-quiet" onClick={reports.reload}>
            Refresh list
          </button>
        }
      >
        Export a saved analysis as PDF or CSV. Assistant answers can be exported from the chat.
      </PageHeader>
      {error && <Notice tone="bad">{error}</Notice>}
      <section className="mb-8">
        <h2 className="mb-2 font-semibold">Create from a saved analysis</h2>
        {analyses.loading ? (
          <Loading />
        ) : analyses.data?.length ? (
          <ul className="card divide-y divide-line">
            {analyses.data.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3">
                <div className="min-w-0">
                  <p className="text-sm font-medium break-words">{a.title}</p>
                  <p className="text-xs text-muted">
                    {KIND[a.kind]} · {formatDateTime(a.created_at)}
                  </p>
                </div>
                <ReportButtons kind={a.kind} sourceId={a.id} />
              </li>
            ))}
          </ul>
        ) : (
          <Empty title="No saved analyses">
            Compare versions in <Link className="text-brand underline" to="/changes">Change intelligence</Link> or upload a policy in{" "}
            <Link className="text-brand underline" to="/compliance">Compliance analysis</Link>.
          </Empty>
        )}
      </section>
      <section>
        <h2 className="mb-2 font-semibold">Generated reports</h2>
        {reports.loading ? (
          <Loading />
        ) : reports.error ? (
          <Notice tone="bad">{reports.error}</Notice>
        ) : reports.data?.length ? (
          <ul className="card divide-y divide-line">
            {reports.data.map((r) => (
              <li key={r.id} className="flex items-center justify-between gap-3 px-5 py-3">
                <div className="min-w-0">
                  <p className="text-sm font-medium break-words">{r.title}</p>
                  <p className="text-xs text-muted">
                    {KIND[r.kind]} · {formatDateTime(r.created_at)} · {(r.size_bytes / 1024).toFixed(0)} KB
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-3">
                  <Tag>{r.format.toUpperCase()}</Tag>
                  <button className="btn btn-quiet p-2!" aria-label={`Download ${r.title} as ${r.format.toUpperCase()}`} onClick={() => download(r)}>
                    <Download size={15} />
                  </button>
                </div>
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-muted">Reports you export are listed here.</p>
        )}
      </section>
    </>
  );
}
