import { Search } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Drawer, Empty, Loading, Notice, OfficialLink, PageHeader, Tag } from "../components/ui";
import { api, errorText, formatDate, formatDateTime, location, useApi } from "../lib/api";
import type { Dashboard, Doc, DocDetail, Hit } from "../lib/types";

const PAGE = 20;

export default function Explorer() {
  const [params, setParams] = useSearchParams();
  const facets = useApi<Dashboard>("/dashboard");
  const [text, setText] = useState(params.get("q") ?? "");
  const [hits, setHits] = useState<Hit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState("");

  const get = (k: string) => params.get(k) ?? "";
  const update = (changes: Record<string, string>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) v ? next.set(k, v) : next.delete(k);
    if (!("page" in changes) && !("doc" in changes)) next.delete("page");
    setParams(next);
  };
  const q = get("q");
  const inText = get("in") === "text";
  const page = Number(get("page")) || 0;
  const [category, docType, from, to, status] = ["category", "type", "from", "to", "status"].map(get);

  const query = new URLSearchParams({ limit: String(PAGE), offset: String(page * PAGE), sort: get("sort") || "newest" });
  if (q) query.set("q", q);
  if (category) query.set("category", category);
  if (docType) query.set("doc_type", docType);
  if (from) query.set("date_from", from);
  if (to) query.set("date_to", to);
  if (status) query.set("status", status);
  const list = useApi<{ total: number; items: Doc[] }>(inText && q ? null : `/documents?${query}`);

  useEffect(() => {
    if (!inText || !q) return setHits(null);
    let live = true;
    setSearching(true);
    setSearchError("");
    api
      .post<{ hits: Hit[] }>("/search", {
        query: q,
        top_k: 20,
        filters: {
          category: category || null,
          doc_type: docType || null,
          date_from: from || null,
          date_to: to || null,
          include_superseded: status !== "current",
        },
      })
      .then((r) => live && setHits(status === "superseded" ? r.hits.filter((h) => !h.is_current) : r.hits))
      .catch((e) => live && setSearchError(errorText(e)))
      .finally(() => live && setSearching(false));
    return () => {
      live = false;
    };
  }, [q, inText, category, docType, from, to, status]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    update({ q: text.trim() });
  };
  const doc = get("doc");
  const select = (label: string, key: string, value: string, options: [string, string][]) => (
    <label className="text-xs font-medium text-muted">
      {label}
      <select className="field mt-1" value={value} onChange={(e) => update({ [key]: e.target.value })}>
        {options.map(([v, l]) => (
          <option key={v} value={v}>
            {l}
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <>
      <PageHeader title="Regulatory explorer">Search titles and references, or search inside the text of every indexed document.</PageHeader>
      <div className="card mb-5 p-4">
        <form onSubmit={submit} className="flex flex-col gap-2 sm:flex-row">
          <select aria-label="Search in" className="field sm:w-44" value={inText ? "text" : ""} onChange={(e) => update({ in: e.target.value })}>
            <option value="">Title or reference</option>
            <option value="text">Document text</option>
          </select>
          <input
            className="field flex-1"
            aria-label="Search"
            value={text}
            maxLength={200}
            onChange={(e) => setText(e.target.value)}
            placeholder={inText ? "e.g. time limit for resolving a complaint" : "e.g. Know Your Customer"}
          />
          <button className="btn btn-primary">
            <Search size={15} aria-hidden /> Search
          </button>
        </form>
        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-6">
          {select("Category", "category", category, [["", "All"], ...(facets.data?.by_category ?? []).map((c): [string, string] => [c.name, c.name])])}
          {select("Type", "type", docType, [["", "All"], ...(facets.data?.by_type ?? []).map((c): [string, string] => [c.name, c.name])])}
          {select("Status", "status", status, [["", "All"], ["current", "Latest indexed"], ["superseded", "Superseded"]])}
          {select("Sort", "sort", get("sort"), [["", "Newest first"], ["oldest", "Oldest first"], ["title", "Title"]])}
          <label className="text-xs font-medium text-muted">
            From
            <input type="date" className="field mt-1" value={from} onChange={(e) => update({ from: e.target.value })} />
          </label>
          <label className="text-xs font-medium text-muted">
            To
            <input type="date" className="field mt-1" value={to} onChange={(e) => update({ to: e.target.value })} />
          </label>
        </div>
      </div>

      {inText && q ? (
        searching ? (
          <Loading label="Searching passages" />
        ) : searchError ? (
          <Notice tone="bad">{searchError}</Notice>
        ) : hits?.length ? (
          <ul className="space-y-3">
            {hits.map((h) => (
              <li key={h.chunk_id} className="card p-4">
                <button className="cursor-pointer text-left font-medium hover:underline" onClick={() => update({ doc: h.document_id })}>
                  {h.title}
                </button>
                <p className="mb-2 text-xs text-muted">
                  {formatDate(h.publication_date)} · {location(h)} {!h.is_current && <Tag tone="warn">Superseded</Tag>}
                </p>
                <p className="official line-clamp-5">{h.text}</p>
              </li>
            ))}
          </ul>
        ) : (
          <Empty title="No passages match">Try fewer filters or different words.</Empty>
        )
      ) : list.loading && !list.data ? (
        <Loading label="Loading documents" />
      ) : list.error ? (
        <Notice tone="bad">{list.error}</Notice>
      ) : list.data?.items.length ? (
        <>
          <p className="mb-2 text-sm text-muted">{list.data.total} documents</p>
          <ul className="card divide-y divide-line">
            {list.data.items.map((d) => (
              <li key={d.id}>
                <button onClick={() => update({ doc: d.id })} className="flex w-full cursor-pointer flex-col gap-1 px-5 py-3.5 text-left hover:bg-canvas sm:flex-row sm:items-start sm:gap-6">
                  <span className="w-28 shrink-0 text-sm text-muted tabular-nums">{formatDate(d.publication_date)}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block font-medium">{d.title}</span>
                    <span className="block text-xs break-words text-muted">{d.reference_number ?? "No reference number found"}</span>
                  </span>
                  <span className="flex shrink-0 flex-wrap gap-1.5">
                    <Tag tone="brand">{d.category}</Tag>
                    <Tag>{d.doc_type}</Tag>
                    {!d.is_current && <Tag tone="warn">Superseded</Tag>}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {list.data.total > PAGE && (
            <div className="mt-4 flex items-center justify-between text-sm">
              <button className="btn btn-quiet" disabled={page === 0} onClick={() => update({ page: page > 1 ? String(page - 1) : "" })}>
                Previous
              </button>
              <span className="text-muted">
                Page {page + 1} of {Math.ceil(list.data.total / PAGE)}
              </span>
              <button className="btn btn-quiet" disabled={(page + 1) * PAGE >= list.data.total} onClick={() => update({ page: String(page + 1) })}>
                Next
              </button>
            </div>
          )}
        </>
      ) : (
        <Empty title="No documents match">Clear a filter or change the search words.</Empty>
      )}
      {doc && <DocumentDrawer key={doc} id={doc} onClose={() => update({ doc: "" })} onOpen={(id) => update({ doc: id })} />}
    </>
  );
}

function DocumentDrawer({ id, onClose, onOpen }: { id: string; onClose: () => void; onOpen: (id: string) => void }) {
  const { data: d, error } = useApi<DocDetail>(`/documents/${id}`);
  const [shown, setShown] = useState(20);
  const [fileError, setFileError] = useState("");
  const openCopy = async () => {
    try {
      window.open(URL.createObjectURL(await api.blob(`/documents/${id}/original`)), "_blank", "noopener");
    } catch (e) {
      setFileError(errorText(e));
    }
  };
  const rows: [string, string][] = d
    ? [
        ["Reference", d.reference_number ?? "Not found in the document"],
        ["Published", formatDate(d.publication_date)],
        ["Effective", formatDate(d.effective_date)],
        ["Updated by RBI", formatDate(d.updated_date)],
        ["Applies to", d.applies_to ?? "See document"],
        ["Length", `${d.page_count ? `${d.page_count} pages, ` : ""}${d.word_count.toLocaleString("en-IN")} words`],
        ["Retrieved", formatDateTime(d.retrieved_at)],
        ["SHA-256", d.sha256],
      ]
    : [];
  return (
    <Drawer title={d?.title ?? "Document"} onClose={onClose}>
      {error && <Notice tone="bad">{error}</Notice>}
      {!d && !error && <Loading />}
      {d && (
        <>
          <div className="mb-4 flex flex-wrap gap-2">
            <Tag tone="brand">{d.category}</Tag>
            <Tag>{d.doc_type}</Tag>
            <Tag tone={d.is_current ? "good" : "warn"}>{d.is_current ? "Latest indexed" : "Superseded"}</Tag>
          </div>
          {d.note && <Notice tone="warn">{d.note}</Notice>}
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-sm">
            {rows.map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-muted">{k}</dt>
                <dd className="min-w-0 break-words">{v}</dd>
              </div>
            ))}
          </dl>
          <div className="my-4 flex flex-wrap gap-4">
            <OfficialLink href={d.source_url} />
            {d.official_pdf_url && <OfficialLink href={d.official_pdf_url}>Official PDF</OfficialLink>}
            <button className="cursor-pointer text-sm font-medium text-brand hover:underline" onClick={openCopy}>
              Stored copy
            </button>
          </div>
          {fileError && <Notice tone="bad">{fileError}</Notice>}
          {d.versions.length > 1 && (
            <section className="mb-4 border-t border-line pt-4">
              <h3 className="mb-2 text-sm font-semibold">Versions</h3>
              <ul className="space-y-1 text-sm">
                {d.versions.map((v, i) => (
                  <li key={v.id} className="flex flex-wrap items-center gap-x-3">
                    <button disabled={v.id === d.id} onClick={() => onOpen(v.id)} className="cursor-pointer text-left text-brand hover:underline disabled:cursor-default disabled:text-ink disabled:no-underline">
                      v{v.version_number}, {formatDate(v.publication_date)}
                    </button>
                    {i > 0 && (
                      <Link className="text-xs text-brand hover:underline" to={`/changes?old=${d.versions[i - 1].id}&new=${v.id}`}>
                        Compare with v{d.versions[i - 1].version_number}
                      </Link>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
          <section className="border-t border-line pt-4">
            <h3 className="mb-3 text-sm font-semibold">Extracted text</h3>
            <div className="space-y-5">
              {d.passages.slice(0, shown).map((p) => (
                <div key={p.id}>
                  <p className="mb-1 text-xs text-muted">{location(p)}</p>
                  <p className="official">{p.text}</p>
                </div>
              ))}
            </div>
            {d.passages.length > shown && (
              <button className="btn btn-quiet mt-4" onClick={() => setShown(shown + 40)}>
                Show more ({d.passages.length - shown} passages left)
              </button>
            )}
          </section>
        </>
      )}
    </Drawer>
  );
}
