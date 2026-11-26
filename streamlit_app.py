"""
streamlit_app.py - the web front end.

Run locally:
    venv\\Scripts\\streamlit run streamlit_app.py

How Streamlit works (the one thing to know)
-------------------------------------------
Streamlit re-runs this whole file from top to bottom every time the user clicks or types.
Anything that must survive between re-runs lives in `st.session_state` (a dict per browser tab).
Here we keep two objects there:
    st.session_state.pipeline -> KnowledgeGraphPipeline  (building the graph, step by step)
    st.session_state.qa       -> GraphQA                 (the question-answering chat)

All the real work happens in ./backend; this file only draws the screen and calls it.
"""

import json

import streamlit as st

st.set_page_config(page_title="Agentic Knowledge Graph", page_icon="🕸️", layout="wide")

# Importing the backend imports every agent, which takes a few seconds the first time.
with st.spinner("Loading agents..."):
    from backend.config import missing_settings
    from backend.pipeline import KnowledgeGraphPipeline, GraphQA
    from backend import graph_builder


# ===========================================================================
# Session objects
# ===========================================================================
if "pipeline" not in st.session_state:
    st.session_state.pipeline = KnowledgeGraphPipeline()
pipe: KnowledgeGraphPipeline = st.session_state.pipeline


def get_qa() -> GraphQA:
    if "qa" not in st.session_state:
        st.session_state.qa = GraphQA()
        st.session_state.qa_history = []  # [{"role", "content", "queries"}]
    return st.session_state.qa


# ===========================================================================
# Small drawing helpers
# ===========================================================================
def plan_to_dot(plan: dict) -> str:
    """Turn a construction plan into Graphviz DOT text so Streamlit can draw it."""
    lines = ["digraph { rankdir=TB; node [shape=ellipse, style=filled, fillcolor=\"#dbeafe\", fontsize=16]; edge [fontsize=12];"]
    for rule in plan.values():
        if rule["construction_type"] == "node":
            lines.append(f'"{rule["label"]}";')
        else:
            lines.append(f'"{rule["from_node_label"]}" -> "{rule["to_node_label"]}" '
                         f'[label="{rule["relationship_type"]}"];')
    lines.append("}")
    return "\n".join(lines)


def patterns_to_dot(patterns: list) -> str:
    """Draw the live graph's (label)-[TYPE]->(label) patterns."""
    lines = ["digraph { rankdir=TB; node [shape=ellipse, style=filled, fillcolor=\"#dcfce7\", fontsize=16]; edge [fontsize=12];"]
    for p in patterns:
        if p["from_label"] and p["to_label"]:
            lines.append(f'"{p["from_label"]}" -> "{p["to_label"]}" [label="{p["rel_type"]}"];')
    lines.append("}")
    return "\n".join(lines)


def run_action(spinner_text: str, action) -> bool:
    """Run a slow backend call with a spinner. Show errors nicely instead of a stack trace."""
    try:
        with st.spinner(spinner_text):
            action()
        return True
    except Exception as e:
        st.error(f"{type(e).__name__}: {e}")
        return False


def chat_panel(step: str, placeholder: str, first_message: str = "") -> None:
    """Show a step's conversation and a box to reply to its agent."""
    for msg in pipe.messages(step):
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    if first_message and not pipe.messages(step):
        st.caption(f"💡 Try: *{first_message}*")

    # a form groups the text box + button, and clear_on_submit empties the box afterwards
    with st.form(key=f"form_{step}", clear_on_submit=True):
        text = st.text_area("Your message", placeholder=placeholder, height=80, key=f"input_{step}")
        sent = st.form_submit_button("Send", type="primary")
    if sent and text.strip():
        if run_action("Agent is thinking (it may call several tools)...", lambda: pipe.chat(step, text.strip())):
            st.rerun()  # redraw so the new messages (and maybe the next step) appear


def step_header(number: int, title: str, step: str, done: bool, locked: bool):
    """An expander per step: ✅ when done, 🔒 when an earlier step isn't finished."""
    icon = "✅" if done else ("🔒" if locked else "👉")
    return st.expander(f"{icon} Step {number}: {title}", expanded=(not done and not locked))


# ===========================================================================
# Sidebar: settings, database status, navigation
# ===========================================================================
with st.sidebar:
    st.title("🕸️ Agentic KG")
    page = st.radio("Mode", ["🏗️ Build the graph", "💬 Ask the graph"], label_visibility="collapsed")

    st.divider()
    missing = missing_settings()
    if missing:
        st.error("Missing settings: " + ", ".join(missing))
    else:
        st.caption("✅ All settings found")

    # live database summary
    try:
        summary = graph_builder.graph_summary()
        node_total = sum(r["count"] for r in summary["labels"])
        rel_total = sum(r["count"] for r in summary["relationships"])
        st.metric("Nodes in Neo4j", node_total)
        st.metric("Relationships", rel_total)
    except Exception as e:
        summary = None
        st.error(f"Neo4j not reachable: {e}")

    st.divider()
    with st.expander("⚠️ Danger zone"):
        confirm = st.checkbox("I understand this deletes every node")
        if st.button("Reset database", disabled=not confirm):
            graph_builder.reset_graph()
            st.success("Database cleared.")
            st.rerun()
        if st.button("Start the wizard over"):
            for key in ("pipeline", "qa", "qa_history"):
                st.session_state.pop(key, None)
            st.rerun()


# ===========================================================================
# Page 1: build the graph
# ===========================================================================
def build_page() -> None:
    st.header("Build a knowledge graph with agents")
    st.caption("Each step is one agent. Chat with it, approve its proposal, and its result is "
               "handed to the next agent through session state.")

    # ---- Part A: structured data (CSV) ------------------------------------
    st.subheader("Part A · Domain graph from CSV files")

    # Step 1: goal
    done = pipe.is_done("goal")
    with step_header(1, "Describe your goal (User Intent Agent)", "goal", done, locked=False):
        if done:
            st.json(pipe.state["approved_user_goal"])
        chat_panel("goal", "Describe the graph you want, then approve the agent's summary.",
                   first_message="I want a supply chain analysis graph: a multi-level bill of materials "
                                 "for manufactured products, useful for root cause analysis.")

    # Step 2: files
    locked = not pipe.is_done("goal")
    done = pipe.is_done("files")
    with step_header(2, "Pick source files (File Suggestion Agent)", "files", done, locked):
        if locked:
            st.info("Finish step 1 first.")
        else:
            if done:
                st.success("Approved files: " + ", ".join(pipe.csv_files))
            chat_panel("files", "Ask for suggestions, then reply 'approved'.",
                       first_message="What files can we use for import? Give me a list")

    # Step 3: schema
    locked = not pipe.is_done("files")
    done = pipe.is_done("schema")
    with step_header(3, "Design the schema (Proposal + Critic loop)", "schema", done, locked):
        if locked:
            st.info("Finish step 2 first.")
        else:
            st.caption("The proposal agent designs nodes/relationships; the critic checks them "
                       "and sends feedback; this repeats up to 2 times.")
            plan = pipe.state.get("proposed_construction_plan")
            if not plan:
                if st.button("Propose a schema", type="primary"):
                    if run_action("Proposal and critic agents are working (about 1 minute)...", pipe.propose_schema):
                        st.rerun()
            else:
                st.graphviz_chart(plan_to_dot(plan))
                with st.expander("Critic's last feedback", expanded=False):
                    st.markdown(pipe.state.get("feedback") or "(none)")
                with st.expander("Construction plan (raw)"):
                    st.json(plan)

                if done:
                    st.success("Schema approved.")
                else:
                    feedback = st.text_input("Want changes? Describe them and click Revise.")
                    c1, c2 = st.columns(2)
                    if c1.button("✅ Approve schema", type="primary"):
                        pipe.approve_schema()
                        st.rerun()
                    if c2.button("🔁 Revise with my feedback", disabled=not feedback):
                        if run_action("Revising the schema...", lambda: pipe.propose_schema(feedback)):
                            st.rerun()

    # Step 4: build domain graph
    locked = not pipe.is_done("schema")
    done = bool(pipe.state.get("domain_graph_built"))
    with step_header(4, "Build the domain graph in Neo4j", "domain", done, locked):
        if locked:
            st.info("Approve a schema first.")
        else:
            if st.button("Build from CSV" if not done else "Rebuild from CSV", type="primary"):
                log_box = st.empty()
                lines = []
                log = lambda m: (lines.append(m), log_box.code("\n".join(lines)))
                if run_action("Writing nodes and relationships...", lambda: pipe.build_domain_graph(log=log)):
                    st.rerun()
            if done:
                st.success("Domain graph built. You can already ask questions, or add reviews below.")

    # ---- Part B: unstructured data (reviews) --------------------------------
    st.subheader("Part B · Add product reviews (text) to the graph")

    # Step 5: choose review files
    locked = not pipe.state.get("domain_graph_built")
    done = pipe.is_done("reviews")
    with step_header(5, "Choose review files", "reviews", done, locked):
        if locked:
            st.info("Build the domain graph first.")
        else:
            files = pipe.available_review_files()
            chosen = st.multiselect("Markdown files", files, default=pipe.review_files or files)
            if st.button("Use these files", type="primary", disabled=not chosen):
                pipe.set_review_files(chosen)
                st.rerun()

    # Step 6: entity types
    locked = not pipe.is_done("reviews")
    done = pipe.is_done("entities")
    with step_header(6, "Entity types to extract (NER Agent)", "entities", done, locked):
        if locked:
            st.info("Choose review files first.")
        else:
            if done:
                st.success("Approved entities: " + ", ".join(pipe.state["approved_entities"]))
            chat_panel("entities", "Ask for entity types, then approve them.",
                       first_message="Add product reviews to the knowledge graph to trace product complaints "
                                     "back through the manufacturing process. Propose the entity types.")

    # Step 7: fact types
    locked = not pipe.is_done("entities")
    done = pipe.is_done("facts")
    with step_header(7, "Fact types to extract (Fact Type Agent)", "facts", done, locked):
        if locked:
            st.info("Approve entity types first.")
        else:
            if done:
                st.json(pipe.state["approved_fact_types"])
            chat_panel("facts", "Ask for fact types, then approve them.",
                       first_message="Propose fact types that can be found in the text.")

    # Step 8: build subject graph
    locked = not pipe.is_done("facts")
    done = bool(pipe.state.get("subject_graph_built"))
    with step_header(8, "Extract from reviews + link to the domain graph", "subject", done, locked):
        if locked:
            st.info("Approve fact types first.")
        else:
            st.caption("For every review file: split into chunks → embed → LLM extracts entities/facts "
                       "→ entity resolution links them to domain nodes (CORRESPONDS_TO). "
                       "Takes a few minutes.")
            if st.button("Extract and link" if not done else "Run again", type="primary"):
                log_box = st.empty()
                lines = []
                log = lambda m: (lines.append(m), log_box.code("\n".join(lines)))
                if run_action("Extracting entities from reviews (a few minutes)...",
                              lambda: pipe.build_subject_graph(log=log)):
                    st.rerun()
            if done:
                st.success("Review graph built and linked. Head to 'Ask the graph'!")

    # ---- What the agents passed along -----------------------------------------
    st.divider()
    if summary and summary["patterns"]:
        with st.expander("🔎 Current graph schema in Neo4j"):
            st.graphviz_chart(patterns_to_dot(summary["patterns"]))
    with st.expander("🧠 Shared session state (what the agents handed to each other)"):
        st.code(json.dumps(pipe.state, indent=2, default=str), language="json")


# ===========================================================================
# Page 2: ask questions
# ===========================================================================
EXAMPLE_QUESTIONS = [
    "How many products are there and what are their names?",
    "Which suppliers provide parts for the Malmo Desk?",
    "What issues do customers report about the Stockholm Chair?",
    "Which supplier supplies the most parts?",
]


def ask_page() -> None:
    st.header("Ask the graph")
    st.caption("The Q&A agent reads the graph schema, writes Cypher, runs it (read-only) and answers. "
               "Open 'How this was answered' to see the queries.")
    qa = get_qa()

    # replay the conversation
    for msg in st.session_state.qa_history:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            if msg.get("queries"):
                with st.expander("How this was answered"):
                    for q in msg["queries"]:
                        st.code(q["cypher"], language="cypher")
                        if "error" in q:
                            st.caption(f"❌ error (the agent then retried): {q['error'][:300]}")
                        else:
                            st.caption(f"rows returned: {q.get('rows')}")

    # example questions as one-click buttons (only before the first question)
    clicked = None
    if not st.session_state.qa_history:
        cols = st.columns(2)
        for i, q in enumerate(EXAMPLE_QUESTIONS):
            if cols[i % 2].button(q, key=f"example_{i}"):
                clicked = q

    question = st.chat_input("Ask something about products, parts, suppliers or reviews...") or clicked
    if question:
        st.session_state.qa_history.append({"role": "user", "content": question})
        with st.spinner("Querying the graph..."):
            result = qa.ask(question)
        st.session_state.qa_history.append(
            {"role": "assistant", "content": result["answer"], "queries": result["queries"]})
        st.rerun()

    if st.session_state.qa_history and st.button("Clear conversation"):
        for key in ("qa", "qa_history"):
            st.session_state.pop(key, None)
        st.rerun()


# ===========================================================================
if page.startswith("🏗️"):
    build_page()
else:
    ask_page()
