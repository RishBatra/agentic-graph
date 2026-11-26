# Lesson 2 (KG Construction Part II) - tools for entity resolution,
# connecting the subject graph to the domain graph.

import re

# use the rapidfuzz library for fuzzy text similarity scoring
from rapidfuzz import fuzz

# Convenience libraries for working with Neo4j inside of Google ADK
from neo4j_for_adk import graphdb

#------------------------------------------------------------------------------------------------

def find_unique_entity_labels():
    """Returns all unique entity labels in the subject graph, excluding internal "__" labels."""
    result = graphdb.send_query("""MATCH (n)
        WHERE n:`__Entity__`
        WITH DISTINCT labels(n) AS entity_labels
        UNWIND entity_labels AS entity_label
        WITH entity_label
        WHERE NOT entity_label STARTS WITH "__"
        RETURN collect(DISTINCT entity_label) as unique_entity_labels
        """)
    if result['status'] == 'error':
        raise Exception(result['error_message'])
    return result['query_result'][0]['unique_entity_labels']

#------------------------------------------------------------------------------------------------

def find_unique_entity_keys(entityLabel: str):
    """Returns all unique property keys for subject graph entities with the given label."""
    result = graphdb.send_query("""MATCH (n:$($entityLabel))
    WHERE n:`__Entity__`
    WITH DISTINCT keys(n) as entityKeys
    UNWIND entityKeys as entityKey
    RETURN collect(distinct(entityKey)) as unique_entity_keys
    """, {
        "entityLabel": entityLabel
    })
    if result['status'] == 'error':
        raise Exception(result['error_message'])
    return result['query_result'][0]['unique_entity_keys']

#------------------------------------------------------------------------------------------------

def find_unique_domain_keys(domainLabel: str):
    """Returns all unique property keys for domain graph nodes with the given label."""
    result = graphdb.send_query("""MATCH (n:$($domainLabel))
    WHERE NOT n:`__Entity__` // exclude entities created by the KG builder, these should be domain nodes
    WITH DISTINCT keys(n) as domainKeys
    UNWIND domainKeys as domainKey
    RETURN collect(distinct(domainKey)) as unique_domain_keys
    """, {
        "domainLabel": domainLabel
    })
    if result['status'] == 'error':
        raise Exception(result['error_message'])
    return result['query_result'][0]['unique_domain_keys']

#------------------------------------------------------------------------------------------------

def normalize_key(label: str, key: str) -> str:
    """Normalizes a a property key for a given label.

    Keys are normalized by:
    - lowercase the key
    - remove any leading/trailing whitespace
    - remove label prefix from key
    - replace internal whitespace with "_"

    for example:
        - "Product_name" -> "name"
        - "product name" -> "name"
        - "price" -> "price"
    """
    lowercase_key = key.lower().strip()
    unprefixed_key = re.sub(f"^{label.lower()}[_ ]*", "", lowercase_key)
    normalized_key = re.sub(" ", "_", unprefixed_key)
    return normalized_key

#------------------------------------------------------------------------------------------------

# for a given label, get pairs of entity and domain keys that correlate
def correlate_entity_and_domain_keys(label: str, entity_keys: list[str], domain_keys: list[str], similarity: float = 0.9) -> list[tuple[str, str, float]]:
    correlated_keys = []
    for entity_key in entity_keys:
        for domain_key in domain_keys:
            normalized_entity_key = normalize_key(label, entity_key)
            normalized_domain_key = normalize_key(label, domain_key)
            # rapidfuzz similarity is 0.0 -> 100.0, so divide by 100 for 0.0 -> 1.0
            fuzzy_similarity = (fuzz.ratio(normalized_entity_key, normalized_domain_key) / 100)
            if (fuzzy_similarity > similarity):
                correlated_keys.append((entity_key, domain_key, fuzzy_similarity))
    correlated_keys.sort(key=lambda x: x[2], reverse=True)
    return correlated_keys

#------------------------------------------------------------------------------------------------

def preview_value_similarity(label: str, entity_key: str, domain_key: str, max_distance: float = 0.4, limit: int = 3) -> list:
    """Shows candidate subject/domain value pairs scored with Jaro-Winkler distance (0.0 = exact match)."""
    results = graphdb.send_query("""
    // MATCH all pairs of subject and domain nodes -- this is an expensive cartesian product
    MATCH (entity:$($entityLabel):`__Entity__`), (domain:$($entityLabel))
    WHERE NOT domain:`__Entity__`
    WITH entity, domain, apoc.text.jaroWinklerDistance(entity[$entityKey], domain[$domainKey]) as score
    WHERE score < $maxDistance
    RETURN entity[$entityKey] AS entityValue, domain[$domainKey] AS domainValue, score
    ORDER BY score
    LIMIT $limit
    """, {
        "entityLabel": label,
        "entityKey": entity_key,
        "domainKey": domain_key,
        "maxDistance": max_distance,
        "limit": limit
    })
    if results['status'] == 'error':
        raise Exception(results['error_message'])
    return results['query_result']

#------------------------------------------------------------------------------------------------

def correlate_subject_and_domain_nodes(label: str, entity_key: str, domain_key: str, similarity: float = 0.9) -> dict:
    """Correlate entity and domain nodes based on label, entity key, and domain key,
    where the corresponding values of the entity and domain properties are similar

    For example, if you have a label "Person" and an entity key "name", and a domain key "person_name",
    this function will create a relationship like:
    (:Person:`__Entity__` {name: "John"})-[:CORRESPONDS_TO]->(:Person {person_name: "John"})

    Args:
        label (str): The label of the entity and domain nodes.
        entity_key (str): The key of the entity node.
        domain_key (str): The key of the domain node.
        similarity (float, optional): The similarity threshold for correlation. Defaults to 0.9.

    Returns:
        dict: A dictionary containing the correlation between the entity and domain nodes.
    """
    results = graphdb.send_query("""
    MATCH (entity:$($entityLabel):`__Entity__`),(domain:$($entityLabel))
    WHERE NOT domain:`__Entity__`
      AND apoc.text.jaroWinklerDistance(entity[$entityKey], domain[$domainKey]) < $distance
    MERGE (entity)-[r:CORRESPONDS_TO]->(domain)
    ON CREATE SET r.created_at = datetime() // MERGE sub-clause when the relationship is newly created
    ON MATCH SET r.updated_at = datetime()  // MERGE sub-clause when the relationship already exists
    RETURN $entityLabel as entityLabel, count(r) as relationshipCount
    """, {
        "entityLabel": label,
        "entityKey": entity_key,
        "domainKey": domain_key,
        "distance": (1.0 - similarity)
    })

    if results['status'] == 'error':
        raise Exception(results['error_message'])

    return results['query_result']

#------------------------------------------------------------------------------------------------

def correlate_all_subject_and_domain_nodes(key_similarity: float = 0.8):
    """Loops over all entity labels, correlates their keys, then correlates (and connects) the nodes."""
    for entity_label in find_unique_entity_labels():
        print(f"Correlating entities labeled {entity_label}...")

        entity_keys = find_unique_entity_keys(entity_label)
        domain_keys = find_unique_domain_keys(entity_label)

        correlated_keys = correlate_entity_and_domain_keys(entity_label, entity_keys, domain_keys, similarity=key_similarity)

        if (len(correlated_keys) > 0):
            top_correlated_keypair = correlated_keys[0]
            print("\tbased on:", top_correlated_keypair)
            print("\t", correlate_subject_and_domain_nodes(entity_label, top_correlated_keypair[0], top_correlated_keypair[1]))
        else:
            print("\tNo correlation found")
