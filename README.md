# Market memo: agents propose, code checks, a person approves

Can a second consultant explain a price to a buyer without calling the person who prepared the report? This local demo lets a reviewer trace an average back to the sales, request a revision and approve the result. Approval writes a local file.

**Everything in the data is fictional:** the cities, buildings, companies and prices. **The errors shown below are planted on purpose**, to show how the system reacts. The results are from real runs.

## How it works

```mermaid
flowchart TB
    subgraph S1["1. Collect the deals"]
        direction LR
        P[Planner<br/>agent] --> R[Researcher<br/>agent] --> C1[Check deals<br/>code]
        C1 -- "problems" --> R
    end
    subgraph S2["2. Write the memo"]
        direction LR
        K[Calculate<br/>code] --> W[Writer<br/>agent] --> C2[Check memo<br/>code]
        C2 -- "problems" --> W
    end
    subgraph S3["3. Decide"]
        direction LR
        H[Consultant<br/>person] -- "approve" --> D[Deliver<br/>simulated]
    end
    S1 -- "deals are ok" --> S2
    S2 <-- "memo is ok ↓<br/>↑ reject with comment" --> S3
    classDef agent fill:#dbeafe,stroke:#2563eb,color:#111
    classDef code fill:#dcfce7,stroke:#16a34a,color:#111
    classDef person fill:#fef3c7,stroke:#d97706,color:#111
    class P,R,W agent
    class C1,K,C2 code
    class H person
```

Blue is an agent, green is plain code, yellow is a person.

| Part | What it does | Where |
|---|---|---|
| Planner | Finds the market in the request. Asks a question if it is not clear. | `app/agents.py` |
| Researcher | Reads the sources with tools and collects deals as printed. | `app/agents.py` |
| Check deals | Is the figure really in the source? Is it an office, closed, recent, not a duplicate, in USD per sq ft? | `app/checks.py` |
| Calculate | Conversion, average, median, range. Every result gets an ID. | `app/calc.py` |
| Writer | Writes the memo from the table of results. Cites an ID for each figure. | `app/agents.py`, `prompts/` |
| Check memo | Every figure and date must have an ID and match its value. | `app/checks.py` |
| Approval | The graph stops and saves its state. It continues only after a click. | `app/graph.py`, `app/web.py` |

A check can send work back twice. After that the memo is blocked and cannot be approved. With fewer than three valid deals, no memo is written.

Stack: LangGraph, FastAPI, self-hosted Langfuse, models on Nebius through the OpenAI-compatible API.

## Run it

You need Docker (8 GB of memory for Docker is enough) and a [Nebius Token Factory](https://tokenfactory.nebius.com) key.

```bash
cp .env.example .env
```

Paste your key into `.env`, after `NEBIUS_API_KEY=`. Then:

```bash
docker compose up --build
```

- Review page: http://localhost:8080
- Langfuse: http://localhost:3000 (the login is in `.env`)

Only the model calls leave your machine.

## Case A: bad data

Press **Write memo** on the first page. The Port Meridian sources hide two traps:

- `PM-03` is in **AED per sq m**. All the others are in USD per sq ft.
- `PM-04` is from **March 2024**. That is too old.

The researcher submits sales as printed. The check explains what to fix. The agent requests a conversion and removes the old sale. The expected result is **USD 417.57 per sq ft** across five sales.

1. Click the average at the top of the review page. The five prices are linked to their sources.
2. Click **433.85** to inspect the original quote and conversion for Al Noor House. The calculation is 17,150 × 0.2723 ÷ 10.7639.
3. Request a change with **Reject with comment**. In another window, reopen the memo from **Recent memos**. Compare the last review request with the new draft and check the evidence before approving. Both windows share the same local workspace. There are no user accounts.

## Case B: bad prompt

`writer_v3.md` is deliberately bad. It asks for smooth text, round figures and no source IDs. Try to release it:

```bash
docker compose exec app python -m evals.run v3 --release
```

This runs 16 fictional cases with known answers. Each score must reach 90%, in three runs in a row. Version 3 fails the first run, so the active version does not change. Now the good version (about a minute):

```bash
docker compose exec app python -m evals.run v2 --release
```

Each run is also an experiment in Langfuse, under Datasets, with a trace for each case.

### Results

Recorded with `zai-org/GLM-5.4` on 24 December 2026. Each run has 16 cases. Only 14 call for a memo. The other two require clarification or a stop for insufficient evidence.

| Writer prompt | Runs | First draft passed all checks | Decision |
|---|---|---|---|
| v1, first attempt | 2 | 93% and 79% | not released |
| v2, corrected | 10 | 100% in each run | released |
| v3, deliberately bad | 4 | 0% in each run | rejected |

- **Version 1 was not a planned failure.** The checks showed that the model did small sums on its own, such as a price gap or a count of buildings. Version 2 forbids that.
- **Version 1 passed one run and failed the other.** One good run proves little, so a release needs three.
- **The score uses the first draft**, because retries can hide a bad prompt.
- The source checks were made stricter that evening. After that, v2 ran three more times and v3 once, with the same result. Version 1 was not run again.
- The raw output of these 16 runs is in `docs/results/`.
- The right deals and the right average were found in every case of these runs.

Case A was run ten times with the same settings, five of them after the stricter checks. Both traps were caught every time, and the average was the same. In one run the model returned an empty memo. The check caught it, and the writer tried again.

## Tests

```bash
docker compose exec app python -m pytest -q
```

They cover the arithmetic, each check, and the whole workflow with a scripted model. They need no key.

## What is simplified, and what production needs

| Here | In production |
|---|---|
| Sources are short local files. | Real data pipelines, access rights per project, a record of when each source was loaded. |
| Exchange rates are fixed. | A dated rate from an agreed provider. |
| Anyone who opens the page can approve. It listens only on this computer. | Login, roles, and a record of who approved which version. |
| "Send" writes a file to `outbox/`. | Email or a document system, with protection from sending twice. |
| Each source describes one building in a known format. Code checks price quotes, dates, sale wording and building names. Memo checks compare digits and dates against citations in the same sentence. | Validate each feed separately. Check for omitted deals and review meaning. A misleading comparison or a number written as a word can pass. |
| 16 generated cases. Version 2 was improved on the same cases, so 100% does not prove the same quality on new markets. | Cases from real failures and from users, and a separate set that is not used for tuning. |
| The release check covers the writer prompt. | The same for the other prompts, the model and the tools, inside CI. |
| One process, SQLite, default local passwords. | Postgres, a job queue, secret storage, backups, alerts, cost limits. |

Rebuild the golden set with `python -m evals.generate`. The expected answers come from the generator's own arithmetic, not from `app/calc.py`, so a calculation bug would also show up.
