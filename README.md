# ReguLens AI

An AI regulatory research platform for Indian banking. It indexes official Reserve Bank of India (RBI) documents, answers questions with verifiable citations, compares versions of a regulation, and checks a policy against the indexed rules.

> Research and decision support only. It is not legal advice, not a compliance certification, and not affiliated with the RBI.

![Dashboard](docs/screenshots/dashboard.png)

## What it does

| Page | What you can do |
|---|---|
| Executive dashboard | See the indexed corpus by category, topic, year and type |
| Regulatory explorer | Search by title or inside the text, filter, open a document with its provenance |
| AI assistant | Ask questions and follow-ups. Every statement cites a passage. It refuses when evidence is missing |
| Change intelligence | Compare two versions clause by clause, with the most material changes first |
| Compliance analysis | Upload a policy and see potential gaps beside the closest official provision |
| Reports | Download answers, comparisons and analyses as PDF or CSV |
| Settings | Choose the model provider, tune retrieval, load documents |

More screenshots are in [docs/screenshots](docs/screenshots). A sample output is in [docs/sample-report.pdf](docs/sample-report.pdf).

## Run it with Docker

```bash
# 1. Build and start PostgreSQL, the API and the web app
docker compose up --build -d

# 2. Open the app
open http://localhost:8080     # Linux: xdg-open
```

The database starts empty, so load the documents next. The first load also downloads two small open models (about 110 MB) from Hugging Face.

## Load the RBI documents

The RBI text is not stored in this repository. There are three ways to add it.

**A. From an archive of saved pages** (recommended, no contact with RBI). Unpack the archive so that `data/archive/index.json` exists, then:

```bash
# Copy the saved pages into the container and make them readable by the app
docker compose cp data/archive backend:/app/data/
docker compose exec -u root backend chown -R regulens /app/data

# Parse, chunk, embed and index them (or press "Load saved copies" in Settings)
docker compose exec backend python -m app.ingestion.pipeline --offline
```

**B. From pages you saved in your own browser.** Use a URL listed in `backend/app/ingestion/sources.yaml`:

```bash
# Archive and index one saved page (HTML or PDF)
docker compose cp page.html backend:/tmp/page.html
docker compose exec backend python -m app.ingestion.pipeline --import-page "https://www.rbi.org.in/Scripts/BS_ViewMasDirections.aspx?id=13156" /tmp/page.html
```

**C. Directly from rbi.org.in**, with `python -m app.ingestion.pipeline`. The crawler waits 45 seconds between requests, obeys robots.txt and stops at the first refusal. RBI refused automated access during this project, so expect this to stop early. Please do not work around a refusal.

[docs/corpus.md](docs/corpus.md) lists the 16 documents behind the published results, with URLs, dates and checksums.

## Run it without Docker

Needs Python 3.13 and Node 22. SQLite is used when no database URL is set.

```bash
# API on port 8000
python -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements-dev.txt -c backend/constraints.txt
cd backend && python -m app.ingestion.pipeline --offline   # needs data/archive
uvicorn app.main:app --port 8000

# Web app on port 5173, in a second terminal
cd frontend && npm ci && npm run dev
```

## Choose a language model

Copy `.env.example` to `.env`. No key is needed: the default is **demo mode**, which selects and quotes provisions word for word. It is not an LLM, and the interface says so.

```bash
# Example: any of openai, anthropic, google or ollama
REGULENS_LLM_PROVIDER=openai
OPENAI_API_KEY=...
```

With a provider set, relevant passages, your questions and policy extracts are sent to it. Search, retrieval, citations and version comparison work the same either way. **Provider mode has been tested only with simulated model responses, not with a live provider.**

## Try these

1. *How often must KYC be updated for high-risk customers?* Then ask *And for low-risk customers?*
2. *Within how many days must KYC records be uploaded to CKYCR?*
3. *What changed between the old and new Internal Ombudsman directions?*
4. *What is the capital of France?* The assistant should refuse.
5. In Compliance analysis, upload `samples/hypothetical_kyc_policy.txt`. It has three planted gaps.
6. Upload `samples/hypothetical_policy_with_injection.txt`. The embedded instruction is flagged and ignored.

## How it works

See [docs/architecture.md](docs/architecture.md) for diagrams and design choices, and [docs/api.md](docs/api.md) for the API.

- **Backend:** FastAPI, SQLAlchemy, Alembic, PostgreSQL or SQLite, PyMuPDF, Pydantic
- **Retrieval:** MiniLM embeddings, FAISS, BM25, weighted rank fusion, a cross-encoder reranker
- **Agents:** seven LangGraph nodes with conditional routing, one bounded research loop, retries and stored traces
- **Frontend:** React, TypeScript, Tailwind CSS, Recharts

## Evaluation

Measured with `python -m eval.run` on 65 written questions, split into development and test sets. Settings were tuned on development only, and the test set was run once. Full results: [test](backend/eval/results/test.md), [development](backend/eval/results/dev.md).

| Held-out test set, demo mode | Result |
|---|---|
| Recall@5 / Recall@10 | 0.81 / 0.86 |
| MRR@10 / nDCG@10 | 0.73 / 0.76 |
| Precision@1 / Precision@5 | 0.67 / 0.22 |
| Answerable questions answered | 17 of 25 |
| Answer contains the expected passage | 0.52 |
| First statement is the expected one | 0.44 |
| Citation points to the expected document / passage | 0.88 / 0.38 |
| Answer relevance (cosine similarity to the question) | 0.65 |
| Out-of-scope questions refused | 5 of 7 |
| Statements quoted word for word from their citation | 1.00 |

How to read these:

- Most questions have one expected passage, so Precision@5 cannot go much above 0.2.
- Faithfulness is 1.0 and the unsupported-claim rate 0.0 *by construction*, because demo mode only quotes. They say nothing about an LLM.
- On this small set the reranker did not beat plain hybrid search (MRR 0.727 against 0.735) and it adds about half a second.
- The questions were written by the project author after reading the documents, which can flatter the results.
- Gap analysis labelled 17 of 17 sample statements acceptably, but those samples were also used for tuning. There is no held-out gap test.

## Tests

```bash
cd backend && ruff check . && python -m pytest -q     # 92 tests; set REGULENS_DATABASE_URL to use PostgreSQL
cd frontend && npm run typecheck && npm test          # 9 component tests
cd frontend && npm run e2e -- http://localhost:8080   # 11 browser workflows; needs Playwright, the running app and the corpus
cd backend && python -m eval.run --split dev          # evaluation
```

The browser run sends many requests. If it meets HTTP 429, raise `REGULENS_RATE_LIMIT_PER_MINUTE` and `REGULENS_EXPENSIVE_RATE_LIMIT_PER_MINUTE` on a test server.

## Security

- Keys come only from environment variables and are never returned by the API.
- Set `REGULENS_API_KEYS` before exposing the app. Without it there is no login and every caller is an administrator. Docker Compose binds to localhost only.
- Uploads are checked for type, size and structure, treated as untrusted data, and scanned for embedded instructions.
- Roles, rate limits, an audit log and per-user workspaces are included.

## Known limitations

- **Coverage:** 16 of 39 listed sources. Cards, payments, fraud, IT and cyber security, deposits and interest rates are missing. An answer covers only what is indexed.
- **Page numbers:** the indexed documents are web pages, so citations give paragraph and section. PDF page citations work and are tested, but only with synthetic PDFs.
- **Status:** "latest indexed" is not a promise that a document is in force. Check the official page.
- **Demo mode** often refuses questions asked in everyday words, and sometimes answers a question that is close to, but outside, the collection.
- **Rewritten regulations:** when RBI restructures a direction, a moved clause can appear as one deletion plus one addition.
- **Scanned PDFs** are rejected, because there is no OCR.
- **Scale:** the search index lives in the memory of one API process.
