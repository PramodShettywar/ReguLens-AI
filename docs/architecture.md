# Architecture

```mermaid
flowchart LR
  subgraph Sources
    RBI[Official RBI pages]
    UP[Uploaded policy]
  end
  subgraph Ingestion
    F[Fetcher or saved archive] --> X[Extract text, headings, metadata]
    X --> C[Chunk by clause] --> E[Embed]
  end
  subgraph Storage
    DB[(PostgreSQL or SQLite)]
    IX[FAISS and BM25 in memory]
    FS[Original files, by SHA-256]
  end
  RBI --> F
  E --> DB --> IX
  F --> FS
  UP --> API
  WEB[React web app] --> API[FastAPI]
  API --> G[LangGraph agents]
  G --> IX
  G --> DB
  G -. optional .-> LLM[OpenAI, Anthropic, Gemini or Ollama]
```

## Agent workflow

```mermaid
flowchart TD
  S((start)) --> Q[Query understanding]
  Q -->|question| R[Retrieval]
  Q -->|compare versions| CH[Change analysis]
  Q -->|policy upload| R
  R -->|weak evidence, once| R
  R -->|still no evidence| REP
  R -->|question| RS[Research]
  R -->|policy| CO[Compliance analysis]
  RS --> V[Verification]
  CH --> V
  CO --> V
  V -->|unsupported claims, once| RS
  V --> REP[Report]
  RS -->|no evidence| REP
  REP --> E((end))
```

| Agent | Work |
|---|---|
| Query understanding | Resolves follow-ups, detects intent, sets filters |
| Retrieval | Hybrid search, reranking, one broader retry when evidence is weak |
| Research | Quotes provisions (demo) or drafts cited claims (LLM) |
| Change analysis | Aligns clauses and marks changed limits, duties and prohibitions |
| Compliance analysis | Matches each policy statement to a provision and labels it |
| Verification | Checks every claim against its cited passage: wording, figures, negation |
| Report | Assembles the answer, caveats and sources |

Each step is timed and stored in `agent_runs`. The interface shows it as the agent trace.

## Design choices

- **Text changes and interpretation stay apart.** Differences come from the documents. Any generated summary is labelled.
- **Refuse rather than guess.** A question is answered only if the best passage passes a threshold chosen on the development set.
- **A gap is a lead.** Labels are "potential", and an unclear match goes to human review.
- **Embeddings live in the database**, and the search index is rebuilt from them. There is no second store to keep in step.
- **Originals are content-addressed**, so a rebuild is repeatable and duplicates are detected.
- **A refusal ends the crawl.** HTTP 401, 403, 418 or 429, or a bot-check page sent with status 200, stops the run.

## Where things are

| Path | Contents |
|---|---|
| `backend/app/ingestion` | Fetching, extraction, metadata, chunking, source list |
| `backend/app/retrieval` | Embedding and reranking models, hybrid search |
| `backend/app/agents` | LangGraph state, nodes and graph |
| `backend/app/services` | Clause comparison, gap analysis, verification, reports |
| `backend/app/llm` | Providers and prompts |
| `backend/eval` | Questions, labelled policies, metrics, results |
| `frontend/src/pages` | The seven pages |
