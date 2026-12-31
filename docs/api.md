# API

Interactive documentation is at `http://localhost:8000/docs` when the API runs outside Docker. When `REGULENS_API_KEYS` is set, send the key in the `X-API-Key` header.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Liveness |
| GET | `/api/dashboard` | Corpus totals and chart data |
| GET | `/api/documents` | List and filter documents |
| GET | `/api/documents/{doc_id}` | One document with provenance, versions and text |
| GET | `/api/documents/{doc_id}/original` | The stored original |
| POST | `/api/search` | Hybrid, semantic or keyword passage search |
| POST | `/api/ask` | Ask a question; returns claims, citations, status and trace |
| GET | `/api/conversations` | Your conversations |
| GET | `/api/conversations/{conversation_id}` | Read or delete one conversation |
| DELETE | `/api/conversations/{conversation_id}` | Read or delete one conversation |
| GET | `/api/changes/families` | Regulations with several versions |
| POST | `/api/changes/compare` | Compare two versions |
| POST | `/api/compliance/analyze` | Upload a policy (multipart field `file`) |
| GET | `/api/analyses` | Saved comparisons and analyses |
| GET | `/api/analyses/{analysis_id}` | One saved result |
| POST | `/api/reports` | Create or list reports |
| GET | `/api/reports` | Create or list reports |
| GET | `/api/reports/{report_id}/download` | Download a report |
| GET | `/api/settings` | Read or change settings (change: admin) |
| PUT | `/api/settings` | Read or change settings (change: admin) |
| POST | `/api/ingestion/run` | Load documents (admin); `{"offline": true}` uses saved copies |
| GET | `/api/ingestion/runs` | Recent ingestion runs |
| GET | `/api/runs/{run_id}` | One agent trace |
| GET | `/api/audit` | Audit log (admin) |

```bash
# Ask a question
curl -s localhost:8080/api/ask -H 'Content-Type: application/json' \
  -d '{"question": "How often must KYC be updated for high-risk customers?"}'

# Search inside the documents
curl -s localhost:8080/api/search -H 'Content-Type: application/json' \
  -d '{"query": "periodic updation high-risk", "mode": "hybrid", "top_k": 3}'

# Check a policy
curl -s localhost:8080/api/compliance/analyze -F file=@samples/hypothetical_kyc_policy.txt
```

An answer has `status` (for example `insufficient_evidence`), `claims` with citation ids, `citations` with title, location, date and official URL, and `caveats`. Errors use standard HTTP codes with a `detail` message.
