"""
graph_builder.py - turns the agents' approved plans into real nodes and relationships in Neo4j.

The knowledge graph has three layers:

    1. DOMAIN graph   (from CSV files)      Product -Contains-> Assembly <-Is_Part_Of- Part -Supplied_By-> Supplier
       Built from the "approved_construction_plan" made by the schema proposal + critic agents.

    2. LEXICAL + SUBJECT graph (from markdown reviews)
       Document <- Chunk (review text + embedding) -> extracted entities like Product, Issue, Feature
       Built by neo4j-graphrag's SimpleKGPipeline, using the entity types and fact types
       approved by the NER and fact-type agents.  (code lives in Construction Plan Setup/kg_builder.py)

    3. ENTITY RESOLUTION
       Connects extracted entities to domain nodes, e.g.
       (:Product:__Entity__ {name:"Malmo Desk"}) -CORRESPONDS_TO-> (:Product {product_name:"Malmo Desk"})
       (code lives in Construction Plan Setup/entity_resolution.py)

Why not just call setUp.py?
---------------------------
setUp.py uses `LOAD CSV FROM "file:///..."`, which only works when the CSV files sit inside the
Neo4j *server's* import folder. A cloud database (Neo4j Aura) cannot see your laptop's files.
So here we read the CSV in Python and send the rows to Neo4j as a parameter (`UNWIND $rows`).
This is the same trick kg_builder.load_product_nodes() already uses, applied to every construction.
"""

import csv
import os
from typing import Any, Callable, Dict, List

from backend.config import setup_environment, get_data_dir

setup_environment()  # must run before importing anything that touches Neo4j

from neo4j_for_adk import graphdb          # shared Neo4j connection
from tools import create_uniqueness_constraint  # re-used from Agents/tools.py

BATCH_SIZE = 1000  # rows sent to Neo4j per query


# ===========================================================================
# Small helpers
# ===========================================================================
def _check(result: Dict[str, Any]) -> Dict[str, Any]:
    """neo4j_for_adk returns {'status': 'error', ...} instead of raising. Turn that into an exception."""
    if result.get("status") == "error":
        raise RuntimeError(result["error_message"])
    return result


def _read_csv_rows(source_file: str) -> List[Dict[str, str]]:
    """Read a CSV from the data folder into a list of dicts (one per row)."""
    path = os.path.join(get_data_dir(), source_file)
    with open(path, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _batches(rows: List[Any], size: int = BATCH_SIZE):
    for start in range(0, len(rows), size):
        yield rows[start:start + size]


# ===========================================================================
# 1. DOMAIN graph from the approved construction plan
# ===========================================================================
def import_nodes(node_construction: dict) -> int:
    """Create one node per CSV row, e.g. one :Product per row of products.csv. Returns rows sent."""
    label = node_construction["label"]
    unique_column = node_construction["unique_column_name"]

    # a uniqueness constraint makes MERGE fast and stops duplicates
    _check(create_uniqueness_constraint(label, unique_column))

    rows = _read_csv_rows(node_construction["source_file"])
    # MERGE = "create if missing, otherwise reuse", so running the build twice is safe.
    # $($label) is Cypher's dynamic-label syntax (Neo4j 5.26+ / Aura).
    query = f"""
    UNWIND $rows AS row
    MERGE (n:$($label) {{ `{unique_column}`: row[$unique_column] }})
    FOREACH (k IN $properties | SET n[k] = row[k])
    """
    for batch in _batches(rows):
        _check(graphdb.send_query(query, {
            "rows": batch,
            "label": label,
            "unique_column": unique_column,
            "properties": node_construction.get("properties", []),
        }))
    return len(rows)


def import_relationships(rel_construction: dict) -> int:
    """Connect existing nodes, e.g. (Part)-[:Supplied_By]->(Supplier) for each row of the mapping CSV."""
    from_column = rel_construction["from_node_column"]
    to_column = rel_construction["to_node_column"]

    rows = _read_csv_rows(rel_construction["source_file"])
    query = f"""
    UNWIND $rows AS row
    MATCH (from_node:$($from_label) {{ `{from_column}`: row[$from_column] }}),
          (to_node:$($to_label)     {{ `{to_column}`: row[$to_column] }})
    MERGE (from_node)-[r:$($rel_type)]->(to_node)
    FOREACH (k IN $properties | SET r[k] = row[k])
    """
    for batch in _batches(rows):
        _check(graphdb.send_query(query, {
            "rows": batch,
            "from_label": rel_construction["from_node_label"],
            "from_column": from_column,
            "to_label": rel_construction["to_node_label"],
            "to_column": to_column,
            "rel_type": rel_construction["relationship_type"],
            "properties": rel_construction.get("properties", []),
        }))
    return len(rows)


def construct_domain_graph(construction_plan: dict, log: Callable[[str], None] = print) -> None:
    """Build the whole domain graph: all nodes first (so relationships have something to connect)."""
    nodes = [c for c in construction_plan.values() if c["construction_type"] == "node"]
    rels = [c for c in construction_plan.values() if c["construction_type"] == "relationship"]

    for c in nodes:
        count = import_nodes(c)
        log(f"Nodes  :{c['label']:<12} <- {c['source_file']} ({count} rows)")
    for c in rels:
        count = import_relationships(c)
        log(f"Rels   :{c['relationship_type']:<12} <- {c['source_file']} ({count} rows)")


# ===========================================================================
# 2. LEXICAL + SUBJECT graph from markdown reviews  (re-uses kg_builder.py)
# ===========================================================================
def make_review_entity_schema(approved_entities: List[str], approved_fact_types: dict) -> dict:
    """Turn the NER + fact agents' approved results into the schema SimpleKGPipeline expects."""
    # imported here (not at the top) because it is slow and creates LLM clients
    from kg_builder import make_entity_schema

    # The fact agent sometimes proposes predicates with spaces ("written by"). Relationship types
    # with spaces are awkward in Cypher, so normalise them to WRITTEN_BY before building the schema.
    clean_fact_types = {}
    for fact in approved_fact_types.values():
        predicate = "_".join(fact["predicate_label"].split()).upper()
        clean_fact_types[predicate] = {**fact, "predicate_label": predicate}

    return make_entity_schema(approved_entities, clean_fact_types)


async def extract_from_review_file(file_name: str, entity_schema: dict) -> None:
    """Chunk ONE review file, embed the chunks and let the LLM extract entities + facts.

    Async because SimpleKGPipeline.run_async is async: call it with run_async(...).
    (No logging in here: it runs on the background event loop thread, and Streamlit only
    lets its own script thread draw on the page.)
    """
    import kg_builder

    # neo4j-graphrag asks the LLM for "structured output" (a JSON schema) whenever the LLM class
    # says it supports it, and OpenAILLM says yes. DeepSeek only supports plain JSON mode and
    # rejects the request, so switch the flag off: the extractor then uses JSON mode instead.
    kg_builder.llm_for_neo4j.supports_structured_output = False

    file_path = os.path.join(get_data_dir(), file_name)
    pipeline = kg_builder.make_kg_builder(file_path, entity_schema)
    await pipeline.run_async(file_path=str(file_path))


def resolve_entities(log: Callable[[str], None] = print) -> int:
    """Link extracted entities to domain nodes (CORRESPONDS_TO). Returns the number of links."""
    from entity_resolution import correlate_all_subject_and_domain_nodes

    correlate_all_subject_and_domain_nodes()  # prints its own progress
    result = _check(graphdb.send_query("MATCH ()-[r:CORRESPONDS_TO]->() RETURN count(r) AS links"))
    links = result["query_result"][0]["links"]
    log(f"Entity resolution created/kept {links} CORRESPONDS_TO links")
    return links


CHUNK_VECTOR_INDEX = "chunk_embeddings"


def create_chunk_vector_index(log: Callable[[str], None] = print) -> bool:
    """Create a vector index on Chunk.embedding so the Q&A agent can do semantic search on reviews."""
    result = _check(graphdb.send_query(
        "MATCH (c:Chunk) WHERE c.embedding IS NOT NULL RETURN size(c.embedding) AS dims LIMIT 1"))
    if not result["query_result"]:
        log("No embedded chunks found, skipping vector index.")
        return False
    dims = result["query_result"][0]["dims"]
    _check(graphdb.send_query(f"""
        CREATE VECTOR INDEX `{CHUNK_VECTOR_INDEX}` IF NOT EXISTS
        FOR (c:Chunk) ON (c.embedding)
        OPTIONS {{ indexConfig: {{ `vector.dimensions`: {dims}, `vector.similarity_function`: 'cosine' }} }}
    """))
    log(f"Vector index '{CHUNK_VECTOR_INDEX}' ready ({dims} dimensions)")
    return True


# ===========================================================================
# Inspecting / resetting the graph (used by the UI)
# ===========================================================================
def graph_summary() -> Dict[str, Any]:
    """Counts of nodes per label and relationships per type, plus the connection patterns."""
    labels = _check(graphdb.send_query("""
        MATCH (n) UNWIND labels(n) AS label
        RETURN label, count(*) AS count ORDER BY count DESC"""))["query_result"]
    rels = _check(graphdb.send_query("""
        MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS count ORDER BY count DESC"""))["query_result"]
    patterns = _check(graphdb.send_query("""
        MATCH (a)-[r]->(b)
        WITH [l IN labels(a) WHERE NOT l STARTS WITH '__'][0] AS from_label,
             type(r) AS rel_type,
             [l IN labels(b) WHERE NOT l STARTS WITH '__'][0] AS to_label
        RETURN DISTINCT from_label, rel_type, to_label"""))["query_result"]
    return {"labels": labels, "relationships": rels, "patterns": patterns}


def reset_graph() -> None:
    """Delete ALL nodes and relationships (constraints and indexes are kept)."""
    _check(graphdb.send_query("MATCH (n) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 1000 ROWS"))
