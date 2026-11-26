"""
qa_agent.py - a Google ADK agent that answers questions using the knowledge graph.

It is written in the same style as the agents in ./Agents:
    role_and_goal + hints + chain_of_thought  ->  instruction
    plain Python functions                    ->  tools
    tool_success / tool_error                 ->  tool return values

How it answers a question
-------------------------
    1. get_graph_schema   -> learns which labels, relationships and properties exist
    2. run_cypher         -> writes a READ-ONLY Cypher query, runs it, fixes it if it errors
    3. search_reviews     -> (for opinions/complaints) semantic search over review text chunks
    4. answers in plain English using only what the tools returned

Every Cypher query the agent runs is recorded in session state under "cypher_log"
so the UI can show you exactly how the answer was found.
"""

from typing import Any, Dict

from backend.config import setup_environment

setup_environment()

from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import ToolContext
from neo4j import RoutingControl

from AgentCaller import get_deepseek_api_key
from neo4j_for_adk import graphdb, tool_success, tool_error
from neo4j_for_adk.client import to_python
from backend.graph_builder import CHUNK_VECTOR_INDEX

MAX_ROWS = 50          # never hand the LLM more rows than this
CYPHER_LOG = "cypher_log"

# Same LLM as the other agents
llm = LiteLlm(model="deepseek/deepseek-chat", api_key=get_deepseek_api_key())


# ===========================================================================
# Tools
# ===========================================================================
def _strip_embeddings(value: Any) -> Any:
    """Embeddings are huge lists of floats: useless to the LLM, so remove them from results."""
    if isinstance(value, dict):
        return {k: _strip_embeddings(v) for k, v in value.items() if k != "embedding"}
    if isinstance(value, list):
        return [_strip_embeddings(v) for v in value]
    return value


def get_graph_schema() -> dict:
    """Describes the knowledge graph: node label combinations with counts and example
    properties, plus every (from)-[relationship]->(to) pattern that exists.

    Returns:
        dict: 'status' ('success' or 'error'). On success a 'graph_schema' key with
              'nodes' and 'relationship_patterns'.
    """
    nodes = graphdb.send_query("""
        MATCH (n)
        WITH labels(n) AS labels, collect(n)[0] AS sample, count(*) AS count
        RETURN labels, count,
               [k IN keys(sample) WHERE k <> 'embedding' | k + ': ' + left(toString(sample[k]), 60)]
                 AS example_properties
        ORDER BY count DESC
    """)
    if nodes["status"] == "error":
        return nodes

    patterns = graphdb.send_query("""
        MATCH (a)-[r]->(b)
        RETURN DISTINCT labels(a) AS from_labels, type(r) AS relationship, labels(b) AS to_labels
    """)
    if patterns["status"] == "error":
        return patterns

    return tool_success("graph_schema", {
        "nodes": nodes["query_result"],
        "relationship_patterns": patterns["query_result"],
    })


def run_cypher(cypher_query: str, tool_context: ToolContext) -> dict:
    """Runs a READ-ONLY Cypher query against the knowledge graph and returns up to 50 rows.
    Queries that try to change data (CREATE, MERGE, SET, DELETE...) are rejected by the database.

    Args:
        cypher_query: the Cypher query to run. Prefer returning properties, not whole nodes.

    Returns:
        dict: 'status' ('success' or 'error'). On success a 'query_result' key with a list of rows.
              On error an 'error_message' key; read it, fix the query and try again.
    """
    log_entry = {"cypher": cypher_query}
    try:
        # RoutingControl.READ runs the query in a read transaction: the database itself refuses writes.
        records, _, _ = graphdb.get_driver().execute_query(
            cypher_query,
            routing_=RoutingControl.READ,
            database_=graphdb.database_name,
        )
        rows = [_strip_embeddings(to_python(r.data())) for r in records[:MAX_ROWS]]
        log_entry.update(rows=len(records))
        result = tool_success("query_result", rows)
        if len(records) > MAX_ROWS:
            result["note"] = f"Showing the first {MAX_ROWS} of {len(records)} rows."
    except Exception as e:
        log_entry.update(error=str(e))
        result = tool_error(str(e))

    # remember every query so the UI can show how the answer was produced
    tool_context.state[CYPHER_LOG] = tool_context.state.get(CYPHER_LOG, []) + [log_entry]
    return result


def search_reviews(search_text: str, tool_context: ToolContext) -> dict:
    """Semantic search over product review text. Finds the review chunks whose meaning is
    closest to search_text, even when the exact words differ.
    Use it for questions about opinions, complaints, quality or customer experience.

    Args:
        search_text: what to look for, e.g. "wobbly legs" or "hard to assemble"

    Returns:
        dict: 'status' ('success' or 'error'). On success a 'review_chunks' key: a list of
              {document, text, score, entities}.
    """
    try:
        from kg_builder import embedder  # the same embedder used when the chunks were created
        vector = embedder.embed_query(search_text)
    except Exception as e:
        return tool_error(f"Review search is unavailable (embedding failed: {e}). Use run_cypher instead.")

    result = graphdb.send_query(f"""
        CALL db.index.vector.queryNodes('{CHUNK_VECTOR_INDEX}', 5, $vector) YIELD node, score
        OPTIONAL MATCH (node)-[:FROM_DOCUMENT]->(doc:Document)
        RETURN doc.path AS document, node.text AS text, round(score, 3) AS score,
               [(e:__Entity__)-[:FROM_CHUNK]->(node) | coalesce(e.name, '') + ' (' + labels(e)[0] + ')'] AS entities
    """, {"vector": vector})
    if result["status"] == "error":
        return tool_error(result["error_message"] + " (has the review graph been built yet?)")

    tool_context.state[CYPHER_LOG] = tool_context.state.get(CYPHER_LOG, []) + [
        {"cypher": f"vector search: '{search_text}'", "rows": len(result["query_result"])}]
    return tool_success("review_chunks", result["query_result"])


# ===========================================================================
# Instructions
# ===========================================================================
qa_agent_role_and_goal = """
    You are an expert at answering questions with a Neo4j knowledge graph.
    You translate the user's question into Cypher, run it, and answer using only the results.
"""

qa_agent_hints = """
    About this graph:
    - Domain nodes come from CSV files (for example Product, Assembly, Part, Supplier).
      Their properties are stored as STRINGS, e.g. price "$246", quantity "3".
      Use toFloat(replace(p.price, '$', '')) or toInteger(x) when you need numbers.
    - Nodes extracted from review text also have the label __Entity__ and usually a 'name' property
      (for example (:Issue:__Entity__ {name: "wobbly legs"})).
    - An extracted entity is linked to its matching domain node with CORRESPONDS_TO,
      e.g. (:Product:__Entity__)-[:CORRESPONDS_TO]->(:Product). Follow it to go from reviews to parts and suppliers.
    - Review text lives in Chunk nodes (property 'text'); (Chunk)-[:FROM_DOCUMENT]->(Document),
      and extracted entities point to their chunk with (entity)-[:FROM_CHUNK]->(Chunk).

    Cypher tips:
    - Match names loosely: WHERE toLower(p.product_name) CONTAINS toLower('malmo')
    - Relationship direction matters; check the relationship_patterns from get_graph_schema.
    - Return properties and counts, not whole nodes. Add LIMIT for open-ended questions.
    - Never write data. Only MATCH / OPTIONAL MATCH / WITH / RETURN style queries.
"""

qa_agent_chain_of_thought_directions = """
    Think step by step:
    1. Use the 'get_graph_schema' tool once at the start of a conversation to learn the labels,
       properties and relationship patterns.
    2. Write a Cypher query that answers the question and run it with the 'run_cypher' tool.
    3. If the tool returns an error or no rows, read the message, fix the query (labels, direction,
       property names, spelling) and try again, at most 3 times.
    4. For questions about opinions, complaints or quality, also use the 'search_reviews' tool and/or
       query Issue/Feature entities connected to products.
    5. Answer concisely in plain English, using only facts returned by the tools.
       Mention the key numbers or names. If the graph does not contain the answer, say so clearly.
"""

qa_agent_instruction = f"""
{qa_agent_role_and_goal}
{qa_agent_hints}
{qa_agent_chain_of_thought_directions}
"""

qa_agent = Agent(
    name="graph_qa_agent_v1",
    model=llm,
    description="Answers questions by querying the knowledge graph with Cypher and review search.",
    instruction=qa_agent_instruction,
    tools=[get_graph_schema, run_cypher, search_reviews],
)
