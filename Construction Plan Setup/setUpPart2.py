# Lesson 2 (KG Construction Part II) - runner.
# Chunks the markdown reviews into the lexical graph, extracts the subject graph,
# then connects the subject graph to the domain graph via entity resolution.

import os
import sys
import asyncio

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import warnings
# Ignore all warnings
warnings.filterwarnings("ignore")

import logging
logging.basicConfig(level=logging.CRITICAL)

# Convenience libraries for working with Neo4j inside of Google ADK
from neo4j_for_adk import graphdb

from kg_builder import get_neo4j_import_dir, load_product_nodes, make_entity_schema, make_kg_builder
from entity_resolution import (
    find_unique_entity_labels,
    find_unique_entity_keys,
    find_unique_domain_keys,
    correlate_entity_and_domain_keys,
    preview_value_similarity,
    correlate_all_subject_and_domain_nodes,
)

print("Libraries imported.")

#------------------------------------------------------------------------------------------------

# the approved construction plan should look something like this...
approved_construction_plan = {
    "Assembly": {
        "construction_type": "node",
        "source_file": "assemblies.csv",
        "label": "Assembly",
        "unique_column_name": "assembly_id",
        "properties": ["assembly_name", "quantity", "product_id"]
    },
    "Part": {
        "construction_type": "node",
        "source_file": "parts.csv",
        "label": "Part",
        "unique_column_name": "part_id",
        "properties": ["part_name", "quantity", "assembly_id"]
    },
    "Product": {
        "construction_type": "node",
        "source_file": "products.csv",
        "label": "Product",
        "unique_column_name": "product_id",
        "properties": ["product_name", "price", "description"]
    },
    "Supplier": {
        "construction_type": "node",
        "source_file": "suppliers.csv",
        "label": "Supplier",
        "unique_column_name": "supplier_id",
        "properties": ["name", "specialty", "city", "country", "website", "contact_email"]
    },
    "Contains": {
        "construction_type": "relationship",
        "source_file": "assemblies.csv",
        "relationship_type": "Contains",
        "from_node_label": "Product",
        "from_node_column": "product_id",
        "to_node_label": "Assembly",
        "to_node_column": "assembly_id",
        "properties": ["quantity"]
    },
    "Is_Part_Of": {
        "construction_type": "relationship",
        "source_file": "parts.csv",
        "relationship_type": "Is_Part_Of",
        "from_node_label": "Part",
        "from_node_column": "part_id",
        "to_node_label": "Assembly",
        "to_node_column": "assembly_id",
        "properties": ["quantity"]
    },
    "Supplied_By": {
        "construction_type": "relationship",
        "source_file": "part_supplier_mapping.csv",
        "relationship_type": "Supplied_By",
        "from_node_label": "Part",
        "from_node_column": "part_id",
        "to_node_label": "Supplier",
        "to_node_column": "supplier_id",
        "properties": ["supplier_name", "lead_time_days", "unit_cost", "minimum_order_quantity", "preferred_supplier"]
    }
}

approved_files = [
    "product_reviews/gothenburg_table_reviews.md",
    "product_reviews/helsingborg_dresser_reviews.md",
    "product_reviews/jonkoping_coffee_table_reviews.md",
    "product_reviews/linkoping_bed_reviews.md",
    "product_reviews/malmo_desk_reviews.md",
    "product_reviews/norrkoping_nightstand_reviews.md",
    "product_reviews/orebro_lamp_reviews.md",
    "product_reviews/stockholm_chair_reviews.md",
    "product_reviews/uppsala_sofa_reviews.md",
    "product_reviews/vasteras_bookshelf_reviews.md"
]

# approved entities from the `ner_agent` of Lesson 7
approved_entities = ['Product', 'Issue', 'Feature', 'Location']

# approved fact types from the `relevant_fact_agent` of Lesson 7
approved_fact_types = {
    'has_issue': {'subject_label': 'Product', 'predicate_label': 'has_issue', 'object_label': 'Issue'},
    'includes_feature': {'subject_label': 'Product', 'predicate_label': 'includes_feature', 'object_label': 'Feature'},
    'used_in_location': {'subject_label': 'Product', 'predicate_label': 'used_in_location', 'object_label': 'Location'}
}

#------------------------------------------------------------------------------------------------

async def build_lexical_and_subject_graphs(entity_schema: dict):
    """Runs a KG builder pipeline for every approved markdown file."""
    neo4j_import_dir = get_neo4j_import_dir()

    for file_name in approved_files:
        file_path = os.path.join(neo4j_import_dir, file_name)
        if not os.path.exists(file_path):
            print(f"Skipping missing file: {file_name}")
            continue
        print(f"Processing file: {file_name}")
        kg_builder = make_kg_builder(file_path, entity_schema)
        results = await kg_builder.run_async(file_path=str(file_path))
        print("\tResults:", results.result)
    print("All files processed.")

#------------------------------------------------------------------------------------------------

def main():
    # Check connection to Neo4j by sending a query
    print(graphdb.send_query("RETURN 'Neo4j is Ready!' as message"))

    # load only the Product nodes of the domain graph
    print(load_product_nodes(approved_construction_plan["Product"]))

    # expect to find non-entity nodes with a "Product" label
    print(graphdb.send_query("MATCH (n) WHERE NOT n:`__Entity__` return DISTINCT labels(n) as nonEntityLabels"))

    # the complete entity schema
    entity_schema = make_entity_schema(approved_entities, approved_fact_types)
    print("entity_schema:", entity_schema)

    # chunk the markdown (lexical graph) and extract entities (subject graph)
    asyncio.run(build_lexical_and_subject_graphs(entity_schema))

    # inspect what got extracted before resolving
    print("Unique entity labels:", find_unique_entity_labels())
    label = "Product"
    entity_keys = find_unique_entity_keys(label)
    domain_keys = find_unique_domain_keys(label)
    correlated_keys = correlate_entity_and_domain_keys(label, entity_keys, domain_keys, similarity=0.5)
    print(f"{label} correlated keys (entity key, domain key, similarity score)...", correlated_keys)
    if correlated_keys:
        print("Value similarity preview:", preview_value_similarity(label, correlated_keys[0][0], correlated_keys[0][1]))

    # connect the subject graph to the domain graph
    correlate_all_subject_and_domain_nodes()


if __name__ == "__main__":
    main()
