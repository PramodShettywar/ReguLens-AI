import { Plus, Send, Trash2 } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { ChangeList } from "../components/ChangeList";
import { CitationDrawer, CitationMarks, ReportButtons, SourceList, Trace } from "../components/evidence";
import { Loading, Notice, PageHeader, Tag } from "../components/ui";
import { api, errorText, useApi } from "../lib/api";
import type { Answer, Citation, Dashboard } from "../lib/types";

export const SAMPLES = [
  "How often must KYC be updated for high-risk, medium-risk and low-risk customers?",
  "What is a customer's liability for an unauthorised electronic transaction reported within three days?",
  "Within how many days must KYC records be uploaded to CKYCR?",
  "What changed between the old and new Internal Ombudsman directions?",
];

interface Turn {
  id: string;
  question: string;
  answer?: Answer;
  messageId?: number;
  error?: string;
}

interface StoredMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  payload: Answer;
}

export default function Assistant() {
  const [params, setParams] = useSearchParams();
  const conversations = useApi<{ id: string; title: string }[]>("/conversations");
  const facets = useApi<Dashboard>("/dashboard");
  const [conversationId, setConversationId] = useState(params.get("c") ?? "");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [draft, setDraft] = useState("");
  const [category, setCategory] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [open, setOpen] = useState<Citation | null>(null);
  const end = useRef<HTMLDivElement>(null);

  const load = async (id: string) => {
    setLoadError("");
    try {
      const conv = await api.get<{ messages: StoredMessage[] }>(`/conversations/${id}`);
      const loaded: Turn[] = [];
      for (const m of conv.messages) {
        if (m.role === "user") loaded.push({ id: String(m.id), question: m.content });
        else if (loaded.length) Object.assign(loaded[loaded.length - 1], { answer: m.payload, messageId: m.id });
      }
      setTurns(loaded);
      setConversationId(id);
      setParams({ c: id }, { replace: true });
    } catch (e) {
      setLoadError(errorText(e));
    }
  };
  useEffect(() => {
    if (params.get("c")) void load(params.get("c")!);
    // Only on first render: later changes come from this component itself.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    void end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns.length, busy]);

  const reset = () => {
    setConversationId("");
    setTurns([]);
    setParams({}, { replace: true });
  };
  const ask = async (question: string) => {
    if (busy || question.trim().length < 3) return;
    const id = crypto.randomUUID();
    setTurns((t) => [...t, { id, question }]);
    setDraft("");
    setBusy(true);
    try {
      const answer = await api.post<Answer>("/ask", {
        question,
        conversation_id: conversationId || null,
        filters: { category: category || null },
      });
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, answer, messageId: answer.message_id } : x)));
      setConversationId(answer.conversation_id!);
      setParams({ c: answer.conversation_id! }, { replace: true });
      conversations.reload();
    } catch (e) {
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, error: errorText(e) } : x)));
    } finally {
      setBusy(false);
    }
  };
  const remove = async (id: string) => {
    try {
      await api.remove(`/conversations/${id}`);
      if (id === conversationId) reset();
      conversations.reload();
    } catch (e) {
      setLoadError(errorText(e));
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void ask(draft);
  };

  return (
    <>
      <PageHeader
        title="AI regulatory assistant"
        actions={
          <button className="btn btn-quiet" onClick={reset}>
            <Plus size={15} aria-hidden /> New conversation
          </button>
        }
      >
        Every statement is tied to a passage in an official document. If the evidence is missing, the assistant says so.
      </PageHeader>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-6 lg:grid-cols-[minmax(0,1fr)_220px]">
        <div className="min-w-0">
          {loadError && <Notice tone="bad">{loadError}</Notice>}
          {!turns.length && (
            <div className="card p-5">
              <h2 className="font-semibold">Try a question</h2>
              <ul className="mt-3 space-y-2">
                {SAMPLES.map((s) => (
                  <li key={s}>
                    <button onClick={() => ask(s)} className="w-full cursor-pointer rounded-md border border-line px-3.5 py-2.5 text-left text-sm hover:border-brand hover:bg-brand-soft">
                      {s}
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div className="space-y-6" aria-live="polite">
            {turns.map((t) => (
              <article key={t.id}>
                <p className="mb-3 ml-auto w-fit max-w-[85%] rounded-lg bg-navy px-4 py-2.5 text-white">{t.question}</p>
                {t.error && <Notice tone="bad">{t.error}</Notice>}
                {t.answer && <AnswerCard answer={t.answer} messageId={t.messageId} onCite={setOpen} onAsk={ask} />}
              </article>
            ))}
            {busy && <Loading label="Retrieving and checking evidence" />}
          </div>
          <div ref={end} />
          <form onSubmit={submit} className="card sticky bottom-3 mt-6 p-3 shadow-sm">
            <textarea
              aria-label="Your question"
              rows={2}
              maxLength={2000}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void ask(draft);
                }
              }}
              placeholder={turns.length ? "Ask a follow-up" : "Ask about an RBI requirement"}
              className="w-full resize-none px-1 text-[15px] outline-none"
            />
            <div className="flex items-center justify-between gap-2">
              <select aria-label="Limit to category" className="field w-auto! py-1.5!" value={category} onChange={(e) => setCategory(e.target.value)}>
                <option value="">All categories</option>
                {facets.data?.by_category.map((c) => <option key={c.name}>{c.name}</option>)}
              </select>
              <button className="btn btn-primary" disabled={busy || draft.trim().length < 3}>
                <Send size={15} aria-hidden /> Ask
              </button>
            </div>
          </form>
        </div>
        <aside className="min-w-0">
          <h2 className="mb-2 text-sm font-semibold">Conversations</h2>
          {conversations.data?.length ? (
            <ul className="space-y-1">
              {conversations.data.map((c) => (
                <li key={c.id} className={`flex items-center rounded-md ${c.id === conversationId ? "bg-brand-soft" : "hover:bg-white"}`}>
                  <button onClick={() => load(c.id)} className="min-w-0 flex-1 cursor-pointer truncate px-2.5 py-1.5 text-left text-sm" title={c.title}>
                    {c.title}
                  </button>
                  <button onClick={() => remove(c.id)} aria-label={`Delete conversation: ${c.title}`} className="cursor-pointer p-2 text-muted hover:text-bad">
                    <Trash2 size={14} />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-muted">Your conversations appear here.</p>
          )}
        </aside>
      </div>
      {open && <CitationDrawer citation={open} onClose={() => setOpen(null)} />}
    </>
  );
}

export function AnswerCard({ answer: a, messageId, onCite, onAsk }: { answer: Answer; messageId?: number; onCite: (c: Citation) => void; onAsk: (q: string) => void }) {
  if (a.status === "error") return <Notice tone="bad">The workflow failed: {a.error}. Try again.</Notice>;
  const sources = [...a.citations, ...(a.related ?? [])];
  const cite = (id: string) => {
    const found = sources.find((c) => c.id === id);
    if (found) onCite(found);
  };
  const direct = a.claims.filter((c) => c.kind === "answer");
  const rest = a.claims.filter((c) => c.kind !== "answer");
  const extracted = !a.generated_by_llm;
  const none = a.status === "insufficient_evidence";
  return (
    <div className="card divide-y divide-line">
      <div className="p-5">
        <div className="mb-3 flex flex-wrap gap-2">
          {none ? (
            <Tag tone="warn">Insufficient evidence</Tag>
          ) : a.comparison ? (
            <Tag tone="brand">Version comparison</Tag>
          ) : (
            <Tag tone={extracted ? "neutral" : "brand"}>{extracted ? "Demo mode: quoted from the regulation, no LLM" : `AI-generated by ${a.mode}`}</Tag>
          )}
        </div>
        {none || a.comparison ? (
          <p>{a.answer}</p>
        ) : (
          direct.map((c, i) => (
            <p key={i} className={extracted ? "official text-base" : "text-base"}>
              {c.text}
              <CitationMarks ids={c.citations} onOpen={cite} />
            </p>
          ))
        )}
        {rest.length > 0 && !a.comparison && (
          <>
            <h3 className="mt-5 mb-2 text-sm font-semibold">Regulatory requirements</h3>
            <ul className="space-y-3">
              {rest.map((c, i) => (
                <li key={i} className={extracted ? "official" : "text-[15px]"}>
                  {c.text}
                  <CitationMarks ids={c.citations} onOpen={cite} />
                </li>
              ))}
            </ul>
          </>
        )}
        {a.comparison && (
          <div className="mt-4">
            <ChangeList changes={a.comparison.changes} />
          </div>
        )}
      </div>
      {a.citations.length > 0 && (
        <div className="p-5">
          <h3 className="mb-3 text-sm font-semibold">Official sources</h3>
          <SourceList citations={a.citations} onOpen={cite} />
        </div>
      )}
      {none && !!a.related?.length && (
        <div className="p-5">
          <h3 className="mb-3 text-sm font-semibold">Closest passages, which may not answer the question</h3>
          <SourceList citations={a.related} onOpen={cite} />
        </div>
      )}
      <div className="space-y-3 p-5">
        {[...a.warnings, ...a.caveats].map((w) => (
          <Notice key={w} tone="warn">
            {w}
          </Notice>
        ))}
        {a.follow_ups.length > 0 && (
          <div className="flex flex-wrap gap-2">
            {a.follow_ups.map((f) => (
              <button key={f} onClick={() => onAsk(f)} className="cursor-pointer rounded-md border border-line px-3 py-1.5 text-left text-sm text-brand hover:bg-brand-soft">
                {f}
              </button>
            ))}
          </div>
        )}
        <div className="flex flex-wrap items-start justify-between gap-3">
          <Trace steps={a.trace} duration={a.duration_ms} mode={a.mode} />
          {messageId && !none && <ReportButtons kind="answer" sourceId={String(messageId)} />}
        </div>
        <p className="text-xs text-muted">{a.disclaimer}</p>
      </div>
    </div>
  );
}
