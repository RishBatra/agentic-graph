# Lesson 2 (KG Construction Part II) - tools for chunking markdown into the
# lexical graph and extracting entities into the subject graph.

import os
import re
import csv
from pathlib import Path
from typing import Dict, Optional, Union

from dotenv import load_dotenv
load_dotenv()

from neo4j_graphrag.experimental.pipeline.kg_builder import SimpleKGPipeline
from neo4j_graphrag.components.text_splitters.base import TextSplitter
from neo4j_graphrag.components.data_loader import DataLoader
from neo4j_graphrag.components.types import TextChunk, TextChunks, LoadedDocument, DocumentInfo
from neo4j_graphrag.llm import OpenAILLM
from neo4j_graphrag.embeddings import OpenAIEmbeddings

# Convenience libraries for working with Neo4j inside of Google ADK
from neo4j_for_adk import graphdb

#------------------------------------------------------------------------------------------------

def get_neo4j_import_dir() -> str:
    """Returns the local directory holding the CSV and markdown files.
    Uses NEO4J_IMPORT_DIR when it exists, otherwise falls back to Agents/data in this project."""
    env_dir = os.getenv("NEO4J_IMPORT_DIR")
    if env_dir and os.path.isdir(env_dir.strip()):
        return env_dir.strip()
    return str(Path(__file__).resolve().parent.parent / "Agents" / "data")

#------------------------------------------------------------------------------------------------

def load_product_nodes(product_construction: dict) -> dict:
    """Loads only the Product nodes of the domain graph, using the Product node construction rule.
    These are the only domain nodes the subject graph gets connected to in this lesson.
    Reads the CSV locally (instead of LOAD CSV) so the Neo4j server import dir doesn't matter."""
    label = product_construction["label"]
    unique_column_name = product_construction["unique_column_name"]
    properties = product_construction["properties"]

    constraint_name = f"{label}_{unique_column_name}_constraint"
    graphdb.send_query(f"""CREATE CONSTRAINT `{constraint_name}` IF NOT EXISTS
    FOR (n:`{label}`)
    REQUIRE n.`{unique_column_name}` IS UNIQUE""")

    csv_path = os.path.join(get_neo4j_import_dir(), product_construction["source_file"])
    with open(csv_path, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    query = f"""UNWIND $rows AS row
    MERGE (n:$($label) {{ {unique_column_name} : row[$unique_column_name] }})
    FOREACH (k IN $properties | SET n[k] = row[k])
    RETURN count(n) AS loaded
    """
    return graphdb.send_query(query, {
        "rows": rows,
        "label": label,
        "unique_column_name": unique_column_name,
        "properties": properties
    })

#------------------------------------------------------------------------------------------------

# Define a custom text splitter. Chunking strategy could be yet-another-agent
class RegexTextSplitter(TextSplitter):
    """Split text using regex matched delimiters."""
    def __init__(self, re: str):
        self.re = re

    def iter_chunks(self, text: str):
        """Yields chunks of text split on the regex delimiter."""
        for (i, chunk_text) in enumerate(re.split(self.re, text)):
            yield TextChunk(text=str(chunk_text), index=i)

    async def run(self, text: str) -> TextChunks:
        """Splits a piece of text into chunks."""
        return TextChunks(chunks=list(self.iter_chunks(text)))

#------------------------------------------------------------------------------------------------

# custom file data loader
class MarkdownDataLoader(DataLoader):
    def extract_title(self, markdown_text):
        # Define a regex pattern to match the first h1 header
        pattern = r'^# (.+)$'

        # Search for the first match in the markdown text
        match = re.search(pattern, markdown_text, re.MULTILINE)

        # Return the matched group if found
        return match.group(1) if match else "Untitled"

    async def run(self, filepath: Union[str, Path], metadata: Optional[Dict[str, str]] = None) -> LoadedDocument:
        with open(filepath, "r", encoding="utf-8") as f:
            markdown_text = f.read()
        doc_headline = self.extract_title(markdown_text)
        markdown_info = DocumentInfo(
            path=str(filepath),
            metadata={
                "title": doc_headline,
            }
        )
        return LoadedDocument(text=markdown_text, document_info=markdown_info)

#------------------------------------------------------------------------------------------------

# No OpenAI key in this project, so use OpenAI-compatible endpoints:
# DeepSeek for entity+relation extraction, Gemini for chunk embeddings.
llm_for_neo4j = OpenAILLM(
    model_name="deepseek-chat",
    model_params={"temperature": 0},
    base_url="https://api.deepseek.com",
    api_key=os.getenv("DEEPSEEK_API_KEY"),
)

embedder = OpenAIEmbeddings(
    model="gemini-embedding-001",
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
    api_key=os.getenv("GEMINI_API_KEY"),
)

# use the same driver set up by neo4j_for_adk.py
neo4j_driver = graphdb.get_driver()

#------------------------------------------------------------------------------------------------

def make_entity_schema(approved_entities: list[str], approved_fact_types: dict) -> dict:
    """Builds the entity schema from the approved entities and approved fact types."""
    # approved entities list can be used directly
    schema_node_types = approved_entities

    # the keys from approved fact types dictionary can be used for relationship types
    schema_relationship_types = [key.upper() for key in approved_fact_types.keys()]

    # rewrite the fact types into a list of tuples
    schema_patterns = [
        [fact['subject_label'], fact['predicate_label'].upper(), fact['object_label']]
        for fact in approved_fact_types.values()
    ]

    return {
        "node_types": schema_node_types,
        "relationship_types": schema_relationship_types,
        "patterns": schema_patterns,
        "additional_node_types": False, # True would be less strict, allowing unknown node types
    }

#------------------------------------------------------------------------------------------------

def file_context(file_path: str, num_lines=5) -> str:
    """Helper function to extract the first few lines of a file

    Args:
        file_path (str): Path to the file
        num_lines (int, optional): Number of lines to extract. Defaults to 5.

    Returns:
        str: First few lines of the file
    """
    with open(file_path, 'r', encoding='utf-8') as f:
        lines = []
        for _ in range(num_lines):
            line = f.readline()
            if not line:
                break
            lines.append(line)
    return "\n".join(lines)

#------------------------------------------------------------------------------------------------

# per-chunk entity extraction prompt, with context
def contextualize_er_extraction_prompt(context: str) -> str:
    """Creates a prompt with pre-amble file content for context during entity+relationship extraction.
    The context is concatenated into the string, which later will be used as a template
    for values like {schema} and {text}.
    """
    general_instructions = """
    You are a top-tier algorithm designed for extracting
    information in structured formats to build a knowledge graph.

    Extract the entities (nodes) and specify their type from the following text.
    Also extract the relationships between these nodes.

    Return result as JSON using the following format:
    {{"nodes": [ {{"id": "0", "label": "Person", "properties": {{"name": "John"}} }}],
    "relationships": [{{"type": "KNOWS", "start_node_id": "0", "end_node_id": "1", "properties": {{"since": "2024-08-01"}} }}] }}

    Use only the following node and relationship types (if provided):
    {schema}

    Assign a unique ID (string) to each node, and reuse it to define relationships.
    Do respect the source and target node types for relationship and
    the relationship direction.

    Make sure you adhere to the following rules to produce valid JSON objects:
    - Do not return any additional information other than the JSON in it.
    - Omit any backticks around the JSON - simply output the JSON on its own.
    - The JSON object must not wrapped into a list - it is its own JSON object.
    - Property names must be enclosed in double quotes
    """

    # escape braces in the file content so it isn't treated as a template variable
    safe_context = context.replace("{", "{{").replace("}", "}}")
    context_goes_here = f"""
    Consider the following context to help identify entities and relationships:
    <context>
    {safe_context}
    </context>"""

    input_goes_here = """
    Input text:

    {text}
    """

    return general_instructions + "\n" + context_goes_here + "\n" + input_goes_here

#------------------------------------------------------------------------------------------------

def make_kg_builder(file_path: str, entity_schema: dict) -> SimpleKGPipeline:
    """Builds a KG builder for a given file, which is used to contextualize the chunking and entity extraction."""
    context = file_context(file_path)
    contextualized_prompt = contextualize_er_extraction_prompt(context)

    return SimpleKGPipeline(
        llm=llm_for_neo4j, # the LLM to use for Entity and Relation extraction
        driver=neo4j_driver,  # a neo4j driver to write results to graph
        embedder=embedder,  # an Embedder for chunks
        from_file=True,   # True because you will use a custom loader
        file_loader=MarkdownDataLoader(), # the custom loader for Markdown
        text_splitter=RegexTextSplitter("---"), # the splitter you defined above
        schema=entity_schema, # that you just defined above
        prompt_template=contextualized_prompt,
        neo4j_database=graphdb.database_name,
    )
