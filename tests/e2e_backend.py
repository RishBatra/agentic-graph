"""
End-to-end test of the backend: drives every agent with scripted user replies,
builds the graph in Neo4j, then asks the Q&A agent questions.

Needs: Neo4j running + DEEPSEEK_API_KEY (+ GEMINI_API_KEY for the review step).
Calls real LLMs, so it takes several minutes and costs a few cents.

Run from the project root:
    venv\\Scripts\\python.exe tests\\e2e_backend.py            # everything
    venv\\Scripts\\python.exe tests\\e2e_backend.py structured # stop after the CSV domain graph
    venv\\Scripts\\python.exe tests\\e2e_backend.py qa         # only the Q&A agent (graph must exist)
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # make "backend" importable

from backend.pipeline import KnowledgeGraphPipeline, GraphQA
from backend import graph_builder


def banner(text: str) -> None:
    print("\n" + "=" * 80 + f"\n{text}\n" + "=" * 80, flush=True)


def chat_until_done(pipe: KnowledgeGraphPipeline, step: str, messages: list[str]) -> None:
    """Send scripted messages until the step's result appears in state."""
    for message in messages:
        pipe.chat(step, message)
        if pipe.is_done(step):
            return
    raise AssertionError(f"step '{step}' did not finish. Chat so far: {pipe.messages(step)}")


def run_structured(pipe: KnowledgeGraphPipeline) -> None:
    banner("STEP goal: user intent agent")
    chat_until_done(pipe, "goal", [
        "I want a supply chain analysis graph: a multi-level bill of materials for manufactured "
        "products (products, assemblies, parts, suppliers), useful for root cause analysis.",
        "Yes, that's right. I approve this goal.",
        "Approved. Please record it.",
    ])
    print("approved_user_goal =", pipe.state["approved_user_goal"])

    banner("STEP files: file suggestion agent")
    chat_until_done(pipe, "files", [
        "What files can we use for import? Give me a list",
        "Approved",
        "Yes, approve the suggested files.",
    ])
    print("csv files =", pipe.csv_files)

    banner("STEP schema: proposal + critic loop")
    t = time.time()
    pipe.propose_schema()
    plan = pipe.state["proposed_construction_plan"]
    print(f"({time.time() - t:.0f}s) critic feedback: {pipe.state.get('feedback')!r}")
    for key, rule in plan.items():
        print(" ", key, "->", {k: v for k, v in rule.items() if k != "properties"})
    assert any(r["construction_type"] == "node" for r in plan.values()), "no node constructions"
    pipe.approve_schema()

    banner("STEP domain: build graph from CSV")
    pipe.build_domain_graph()
    print(graph_builder.graph_summary())


def run_unstructured(pipe: KnowledgeGraphPipeline) -> None:
    banner("STEP reviews: choose markdown files")
    pipe.set_review_files(pipe.available_review_files())
    print(pipe.review_files)

    banner("STEP entities: NER agent")
    chat_until_done(pipe, "entities", [
        "Add product reviews to the knowledge graph to trace product complaints back through "
        "the manufacturing process. Propose the entity types.",
        "Looks good, I approve the proposed entities.",
        "Approved, please record the approval.",
    ])
    print("approved_entities =", pipe.state["approved_entities"])

    banner("STEP facts: fact type agent")
    chat_until_done(pipe, "facts", [
        "Propose fact types that can be found in the text.",
        "I approve these fact types.",
        "Approved, please record the approval.",
    ])
    print("approved_fact_types =", pipe.state["approved_fact_types"])

    banner("STEP subject: extract from reviews + entity resolution")
    t = time.time()
    pipe.build_subject_graph()
    print(f"({time.time() - t:.0f}s)", graph_builder.graph_summary())


def run_qa(questions: list[str]) -> None:
    banner("Q&A agent")
    qa = GraphQA()
    for q in questions:
        result = qa.ask(q)
        print(f"\nQ: {q}\nA: {result['answer']}")
        for entry in result["queries"]:
            print("   cypher:", " ".join(entry["cypher"].split())[:200], "| rows:", entry.get("rows"),
                  "| error:" if "error" in entry else "", entry.get("error", "")[:120])


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    pipe = KnowledgeGraphPipeline()

    if mode in ("all", "structured"):
        run_structured(pipe)
    if mode == "all":
        run_unstructured(pipe)

    questions = [
        "How many products are there and what are their names?",
        "Which suppliers provide parts for the Malmo Desk?",
    ]
    if mode in ("all", "qa"):
        questions.append("What issues do customers report about the Stockholm Chair, and which suppliers supply its parts?")
    run_qa(questions)
    banner("DONE")
