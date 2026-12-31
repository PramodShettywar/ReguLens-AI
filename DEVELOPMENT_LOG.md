# Development log

## Status

| Phase | State |
|---|---|
| 1. Requirements and architecture | Done |
| 2. Ingestion of official documents | Partly done: 16 of 39 listed sources. RBI then refused automated access |
| 3. Hybrid retrieval with reranking | Done |
| 4. LangGraph agents | Done |
| 5. Change detection | Done, 3 version pairs |
| 6. Compliance gap analysis | Done |
| 7. Backend API | Done |
| 8. React dashboard | Done |
| 9. Evaluation | Done in demo mode. Not run with a live LLM |
| 10. Docker | Done |
| 11. Documentation | Done |

## Decisions

- **Demo mode quotes, it does not write.** This keeps the product useful without a key and makes its limits obvious.
- **HTML pages, not PDFs, for RBI.** The PDF host answered with bot checks, so it was removed from the allowed hosts.
- **RBI text is not committed.** The repository holds URLs, dates and checksums.
- **Thresholds were set on development questions.** The test split was run once and has not been used for tuning.
- **Tiered limits are compared tier by tier.** An unclear match goes to human review.
- **Exact dependency versions are pinned** in `backend/constraints.txt`.

## Problems met and what was done

| Problem | Resolution |
|---|---|
| RBI's PDF host returned CAPTCHA pages with status 200. They were briefly indexed as documents | Stopped the run, dropped the host, added bot-check detection and a minimum length, rebuilt from genuine pages |
| rbi.org.in answered 418 "not authorized", even at 45 seconds between requests | Ended automated fetching. Added offline loading and import of pages saved by a person |
| Footnote numbers were joined to words, and lists lost their opening line | Fixed in extraction and chunking, with tests |
| "twenty-four" was read as four, and a statute year as a limit | Rewrote quantity parsing, with tests |
| A policy could look compliant by matching another tier's figure | Added tier matching, with tests |
| An exception's date was taken as the effective date | The date is now left blank in that case |
| "Current version" claimed more than the data shows | Renamed to "Latest indexed", with notes on documents RBI has consolidated |
| The Assistant page crashed in current Chromium, because `scrollIntoView` now returns a promise | Fixed the effect. The test stub now behaves like the browser |
| The Assistant page scrolled sideways on phones | Fixed the grid |
| A fresh Docker image installed tokenizers 1.0, which broke embeddings | Limited the version and pinned all tested versions |

## Verification

- 92 backend tests on SQLite and on PostgreSQL 17, and 9 component tests
- 11 browser workflows against the development servers and against Docker Compose with PostgreSQL
- Images were built behind a corporate-style proxy by substituting base images that trust its certificate. The Dockerfiles themselves were unchanged

## Remaining

1. Add the 23 missing sources, with RBI's permission or from pages saved by hand.
2. Evaluate a live LLM provider for faithfulness and refusals.
3. Have a compliance professional write questions and label policies, including a held-out gap set.
4. Improve everyday phrasing and near-topic refusals.
5. Add OCR for scanned PDFs, single sign-on, and a shared index for several API processes.
