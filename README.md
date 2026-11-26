# Agentic Knowledge Graph – web app

A Streamlit front end for the ADK agents in `Agents/`: **build** a Neo4j knowledge graph step by step with agents, then **ask questions** about it in plain English.

## How the code is organised

```
streamlit_app.py          UI only: draws the screen, calls the backend
backend/
  config.py               loads .env / Streamlit secrets, makes Agents/ importable
  async_runner.py         runs async ADK agents from synchronous Streamlit code
  pipeline.py             chains the agents together, passing session state forward
  graph_builder.py        writes approved plans into Neo4j (CSV → nodes/relationships)
  qa_agent.py             NEW agent: question → Cypher (read-only) → answer
Agents/                   your agents (unchanged apart from the LLM in UserIntentAgent.py)
Construction Plan Setup/  kg_builder.py + entity_resolution.py, reused for the review step
tests/e2e_backend.py      drives every agent with scripted replies, no UI
```

Read them in this order: `config.py` → `async_runner.py` → `pipeline.py` → `graph_builder.py` → `qa_agent.py` → `streamlit_app.py`.

## The flow

| Step | Agent | Result written to state |
|---|---|---|
| 1 Goal | User Intent Agent (chat) | `approved_user_goal` |
| 2 Files | File Suggestion Agent (chat) | `approved_files` (CSVs) |
| 3 Schema | Schema Proposal ↔ Critic loop, then you click Approve | `approved_construction_plan` |
| 4 Build | `graph_builder.construct_domain_graph` | Product/Assembly/Part/Supplier in Neo4j |
| 5 Reviews | you pick markdown files | review file list |
| 6 Entities | NER Agent (chat) | `approved_entities` |
| 7 Facts | Fact Type Agent (chat) | `approved_fact_types` |
| 8 Extract | kg_builder (chunks + embeddings + LLM extraction) → entity resolution → vector index | review graph linked with `CORRESPONDS_TO` |
| Ask | Q&A agent: `get_graph_schema`, `run_cypher`, `search_reviews` | answers + the Cypher it used |

## Run locally

1. Start Neo4j (Desktop, with the APOC plugin) and fill `.env` (see `.streamlit/secrets.toml.example` for the names).
2. Install the packages and start the app:

```powershell
venv\Scripts\pip install -r requirements.txt
```
```powershell
venv\Scripts\streamlit run streamlit_app.py
```

To test the backend without the UI (calls real LLMs and takes a few minutes):

```powershell
venv\Scripts\python tests\e2e_backend.py structured
```

## Deploy free (Streamlit Community Cloud + Neo4j Aura Free)

1. Create a free instance at https://console.neo4j.io and save the URI and password it shows.
2. Push this repo to GitHub, **including `Agents/data/`**. `.env` is git-ignored; keep it that way.
3. On https://share.streamlit.io create an app: main file `streamlit_app.py`, **Python 3.14** (see the note below).
4. In the app's *Settings → Secrets*, paste the contents of `.streamlit/secrets.toml.example` with your real values.

Graph building reads CSVs in Python and sends rows with `UNWIND`, so it works on Aura, which can't see local files (unlike `LOAD CSV` in `setUp.py`).

## Notes

- **Python 3.14 is required as-is**: `Agents/AgentCaller.py` uses `Agent`, `Optional`, `Dict` and `Any` in type hints without importing them, and has a typo `Dict[str. Any]`. Python 3.14 evaluates annotations lazily, so it works there; on 3.12/3.13 it fails at import. Adding the imports and fixing the typo would remove this requirement.
- The review step needs a valid `GEMINI_API_KEY` for chunk embeddings (free at https://aistudio.google.com/apikey).
- The Q&A agent runs queries in a read transaction, so the database rejects any write it attempts.
