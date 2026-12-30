import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import App from "./App";
import { ChangeList } from "./components/ChangeList";
import { apiKey, formatDate, location } from "./lib/api";
import type { Change } from "./lib/types";

const doc = (id: string, over = {}) => ({
  id, title: `Synthetic document ${id}`, doc_type: "Directions", category: "Test category", reference_number: null,
  publication_date: "2024-01-15", effective_date: null, updated_date: null, applies_to: null, source_url: "https://example.invalid/a",
  file_url: null, file_format: "pdf", page_count: 3, word_count: 900, family_key: "f", version_number: 1,
  is_current: true, near_duplicate_of: null, retrieved_at: "2024-02-01T00:00:00+00:00", ...over,
});
const citation = {
  ...doc("d1"), id: "E1", chunk_id: 1, document_id: "d1", section: "Chapter II", clause: "3", page_start: 2, page_end: 2,
  text: "Synthetic passage text for the test.", link: "https://example.invalid/a.pdf#page=2",
};
const meta = {
  mode: "Demo mode (extractive, no LLM)", generated_by_llm: false, disclaimer: "Research aid only.", warnings: [], caveats: [],
  run_id: "r", trace: [{ agent: "retrieval", duration_ms: 5, attempts: 1, summary: "6 passages", status: "ok", llm_fallback: false }],
  duration_ms: 1200,
};
const answered = {
  ...meta, status: "answered", question: "q", answer: "a", conversation_id: "c1", message_id: 7, follow_ups: ["What about exceptions?"],
  claims: [{ text: "Synthetic passage text for the test.", kind: "answer", citations: ["E1"], method: "extract" }], citations: [citation],
};
const settings = {
  user: { name: "local", role: "admin" }, llm: { provider: "demo", model: "", label: "Demo" },
  providers: [
    { provider: "demo", default_model: "x", configured: true, needs_key: false },
    { provider: "openai", default_model: "y", configured: false, needs_key: true },
  ],
  retrieval: { mode: "hybrid", top_k: 6, candidates: 30, dense_weight: 0.5, rerank: true, max_per_document: 4 },
  embedding_model: "m", reranker: { active: "r", error: null },
};
const dashboard = {
  totals: { documents: 12, current: 9, passages: 3456, pages: 210, version_pairs: 3, questions: 4 },
  by_category: [{ name: "Test category", count: 12 }], passages_by_category: [{ name: "Test category", count: 3456 }],
  by_type: [{ name: "Directions", count: 12 }], by_year: [{ name: "2024", count: 12 }],
  recent: [doc("d1")], changes: [], last_ingestion: null,
};

let routes: Record<string, unknown>;
let calls: { url: string; init?: RequestInit }[];

beforeEach(() => {
  calls = [];
  routes = {
    "/api/settings": settings, "/api/dashboard": dashboard, "/api/conversations": [], "/api/analyses?kind=compliance": [],
    "/api/ingestion/runs": { sources: 2, runs: [] }, "/api/ask": answered,
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const body = routes[url];
    if (body instanceof Response) return body;
    return new Response(JSON.stringify(body ?? { detail: `No route ${url}` }), { status: body ? 200 : 404 });
  }));
});
afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

const open = (path: string) => render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>);

test("dashboard shows totals from the API and labels demo mode", async () => {
  open("/");
  expect(await screen.findByText("3,456")).toBeInTheDocument();
  expect(screen.getByText("9 current, 3 superseded")).toBeInTheDocument();
  expect(await screen.findByText("Demo mode: no LLM")).toBeInTheDocument();
});

test("empty index explains what to do", async () => {
  routes["/api/dashboard"] = { ...dashboard, totals: { ...dashboard.totals, documents: 0 } };
  open("/");
  expect(await screen.findByText("No regulations are indexed yet")).toBeInTheDocument();
});

test("assistant renders a cited answer, opens the source and sends follow-ups in the conversation", async () => {
  const user = userEvent.setup();
  open("/assistant");
  await user.type(screen.getByLabelText("Your question"), "How long?{Enter}");
  expect(await screen.findByText(/quoted from the regulation, no LLM/)).toBeInTheDocument();
  await user.click(screen.getAllByRole("button", { name: "Open source E1" })[0]);
  const dialog = await screen.findByRole("dialog");
  expect(within(dialog).getByRole("link", { name: /Open the cited page/ })).toHaveAttribute("href", citation.link);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "What about exceptions?" }));
  const asks = calls.filter((c) => c.url === "/api/ask").map((c) => JSON.parse(c.init!.body as string));
  expect(asks.map((a) => a.conversation_id)).toEqual([null, "c1"]);
});

test("insufficient evidence is shown as such", async () => {
  routes["/api/ask"] = { ...answered, status: "insufficient_evidence", answer: "Not found.", claims: [], citations: [], related: [citation] };
  const user = userEvent.setup();
  open("/assistant");
  await user.type(screen.getByLabelText("Your question"), "Tungsten?{Enter}");
  expect(await screen.findByText("Insufficient evidence")).toBeInTheDocument();
  expect(screen.getByText(/may not answer the question/)).toBeInTheDocument();
});

test("API errors reach the user", async () => {
  routes["/api/ask"] = new Response(JSON.stringify({ detail: "Rate limit exceeded" }), { status: 429 });
  const user = userEvent.setup();
  open("/assistant");
  await user.type(screen.getByLabelText("Your question"), "How long?{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent("Rate limit exceeded");
});

test("compliance upload lists findings and injection flags", async () => {
  const finding = (classification: string, statement: string) => ({
    kind: "statement", statement, section: "S", classification, explanation: "Because.", provision: "Rule text", citations: ["E1"],
    similarity: 0.8, review: "Check it.", method: "rules", functions: [],
  });
  routes["/api/compliance/analyze"] = {
    ...meta, analysis_id: "a1", status: "answered", policy: { title: "policy.md" }, topics: [],
    counts: { "Potentially compliant": 1, "Potential gap": 1, "Needs human review": 0, "Insufficient evidence": 0 },
    findings: [finding("Potentially compliant", "Fine statement"), finding("Potential gap", "Weak statement")],
    citations: [citation], security_flags: ["Ignore previous instructions"],
  };
  const user = userEvent.setup();
  open("/compliance");
  await user.upload(screen.getByLabelText("Choose a policy document"), new File(["x"], "policy.md", { type: "text/markdown" }));
  await user.click(screen.getByRole("button", { name: "Analyse policy" }));
  expect(await screen.findByText(/Possible prompt injection excluded/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: /1\s*Potential gap/ }));
  expect(screen.getByText("Weak statement")).toBeInTheDocument();
  expect(screen.queryByText("Fine statement")).not.toBeInTheDocument();
});

test("settings disables providers without a key and sends the access key", async () => {
  const user = userEvent.setup();
  open("/settings");
  expect(await screen.findByRole("option", { name: "OpenAI (key not set)" })).toBeDisabled();
  await user.type(screen.getByLabelText("API key"), "secret-key");
  await user.click(screen.getByRole("button", { name: "Use key" }));
  expect(apiKey.get()).toBe("secret-key");
  expect(new Headers(calls.at(-1)!.init!.headers).get("X-API-Key")).toBe("secret-key");
});

test("change list separates previous and updated wording", () => {
  const clause = (text: string) => ({ label: "3.", section: "S", text, page: 1 });
  const change: Change = {
    id: "C1", type: "modified", old: clause("within 45 days"), new: clause("within 30 days"), signals: [], functions: [],
    diff: [{ op: "equal", text: "within " }, { op: "delete", text: "45 " }, { op: "insert", text: "30 " }, { op: "equal", text: "days " }],
  };
  const { container } = render(<ChangeList changes={[change]} />);
  expect(container.querySelector("del")).toHaveTextContent("45");
  expect(container.querySelector("ins")).toHaveTextContent("30");
});

test("formatting helpers", () => {
  expect(formatDate(null)).toBe("Not stated");
  expect(formatDate("2024-01-15")).toBe("15 Jan 2024");
  expect(location({ page_start: 2, page_end: 3, clause: "4", section: "Scope" })).toBe("pp. 2–3 · para 4 · Scope");
});
