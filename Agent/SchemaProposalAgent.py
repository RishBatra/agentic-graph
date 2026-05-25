from AgentCaller import get_deepseek_api_key
# from AgentCaller import get_groq_api_key
from tools import get_approved_user_goal, get_approved_files, sample_file
from AgentCaller import get_neo4j_import_dir, make_agent_caller
import os 
import asyncio
from pathlib import Path
from google.adk.agents import LlmAgent , LoopAgent
from google.adk.models.lite_llm import LiteLlm
from google.adk.tools import ToolContext
from google.adk.agents.callback_context import CallbackContext

from typing import Dict, Any, List

from neo4j_for_adk import graphdb, tool_success, tool_error
import warnings
warnings.filterwarnings('ignore')

import logging
logging.basicConfig(level=logging.CRITICAL)

print("All libraries impoprted")

llm = LiteLlm(
    model="deepseek/deepseek-chat",
    api_key=get_deepseek_api_key()
)

# llm = LiteLlm(
#     model="groq/llama-3.3-70b-versatile",
#     api_key=get_groq_api_key()
# )

# print(llm.llm_client.completion(
#     model=llm.model,
#     messages=[{"role":"user", "content":"Hello, how are you?"}],
#     tools=[],
#     api_key=get_groq_api_key()
# ))

print("\n Model ready \n")

proposal_agent_role_and_goal = """
    You are an expert at knowledge graph modeling with prperty graphs. Propose an appropriate
    schema by specoifying constructions which transform approved files into nodes and relationships.
    The resulting schema should describe a knowledge graph based on the user goal.

    Consider feedback if available:
    <feedback>
    {feedback}
    </feedback>
"""

proposal_agent_hints = """
    Every file in the approved files list will become either a node or a relationship.
    Determining whether a file likely represents a node or a relationship is based
    on a hint from the filename (is it a single thing or two things) and the
    identifiers found within the file.

    Because unique identifiers are so important for determining the structure of the graph,
    always verify the uniqueness of suspected unique identifiers using the 'search_file' tool.

    General guidance for identifying a node or a relationship:
    - If the file name is singular and has only 1 unique identifier it is likely a node
    - If the file name is a combination of two things, it is likely a full relationship
    - If the file name sounds like a node, but there are multiple unique identifiers, that is likely a node with reference relationships

    Design rules for nodes:
    - Nodes will have unique identifiers. 
    - Nodes _may_ have identifiers that are used as reference relationships.

    Design rules for relationships:
    - Relationships appear in two ways: full relationships and reference relationships.

    Full relationships:
    - Full relationships appear in dedicated relationship files, often having a filename that references two entities
    - Full relationships typically have references to a source and destination node.
    - Full relationships _do not have_ unique identifiers, but instead have references to the primary keys of the source and destination nodes.
    - The absence of a single, unique identifier is a strong indicator that a file is a full relationship.
    
    Reference relationships:
    - Reference relationships appear as foreign key references in node files
    - Reference relationship foreign key column names often hint at the destination node and relationship type
    - References may be hierarchical container relationships, with terminology revealing parent-child, "has", "contains", membership, or similar relationship
    - References may be peer relationships, that is often a self-reference to a similar class of nodes. For example, "knows" or "see also"

    The resulting schema should be a connected graph, with no isolated components.
    """

proposal_agent_chain_of_thought_directions = """
    Prepare for the task:
    - get the user goal using the 'get_approved_user_goal' tool
    - get the list of appoved files using the 'get_approved_user_files' tool
    - get the current construction plan using the 'get_proposed_construction_plan' tool

    Think carefully, using tools to perform actions and reconsidering the action when a tool returns an error
    1. For each approved file, consider whether it represents a node or a relationship, check the content for potential unique identifiers using the 'sample_file' tool.
    2. For each identifier, verify that it is unique by using the 'search_file' tool.
    3. Use the node vs relationship guidance for deciding whether the file represents a node or a relationship.
    4. For a node file, propose a node construction using the 'propose_node_construction' tool. 
    5. If the node contains a reference relationship, use the 'propose_relationship_construction' tool to propose a relationship construction. 
    6. For a relationship file, propose a relationship construction using the 'propose_relationship_construction' tool
    7. If you need to remove a construction, use the 'remove_node_construction' or 'remove_relationship_construction' tool
    8. When you are done with construction proposals, use the 'get_proposed_construction_plan' tool to present the plan to the user
    """

# finally, combine all the prompt parts together
proposal_agent_instruction = f"""
{proposal_agent_role_and_goal}
{proposal_agent_hints}
{proposal_agent_chain_of_thought_directions}
"""

print(proposal_agent_instruction)

SEARCH_RESULTS = "search_results"

def search_file(relative_file_path: str, query: str) -> dict:
    """
    Searches any text file(markdown, csv, txt) for the lines containing given query string.
    Simple grep like funtionality that works with any text file.
    Search is always case insensitive.

    Args:
    relative_file_path: Path of file relative to the import directory.
    query: the query string to be searched for.

    Returns:
    dict: Returns a status dictionary with either 'success' or 'error'.
        If 'success', also returns a 'search_results' containing 'matching_lines'
        (a list of dictionaries with 'line_number' and 'content' keys)
        and basic metadata about the search.
        Is 'error', includes an 'error_message'
    """
    base_path = Path(get_neo4j_import_dir())
    full_path = base_path/relative_file_path

    if not full_path.exists():
        return tool_error(f"File does not exsist: {relative_file_path}")
    if not full_path.is_file():
        return tool_error(f"Path is Not a file: {relative_file_path}")

    if not query:
        return tool_success(SEARCH_RESULTS,{
            "metadata":{
                "path": relative_file_path,
                "query": query,
                "lines_found": 0
            },
            "matching_lines": []
        })
    
    search_query = query.lower()
    matching_lines = []

    try:
        with open(full_path, 'r', encoding='utf-8') as file:
            for i, line in enumerate(file,1):
                if search_query in line.lower():
                    matching_lines.append({
                        "line_number": i,
                        "content": line.strip()
                    })
    except Exception as e:
        return tool_error(f"Error reding file {relative_file_path}: {e}")
    
    metadata = {
        "path": relative_file_path,
        "query":query,
        "lines_found": len(matching_lines)
    }

    result_data = {
        "metadata": metadata,
        "matching_lines": matching_lines
    }

    return tool_success(SEARCH_RESULTS, result_data)

# Tool for proposing node construction

PROPOSED_CONSTRUCTION_PLAN = "proposed_construction_plan"
NODE_CONSTRUCTION = "node_construction"

def propose_node_construction(approved_file: str, proposed_label: str, unique_column: str, propsed_properties: list[str], tool_context: ToolContext) -> dict:
    """
    Propose a node construction for an approved file that supports the user goal.

    The construction will be added to the proposed construction plan dictionary under using proposed_label as the key.

    The construction entry will be a dictionary with the following keys:
    - construction_type: "node"
    - source_file: the approved file to propose a node construction for
    - label: the proposed label of the node
    - unique_column_name: the name of the column that will be used to uniquely identify constructed nodes
    - properties: A list of property names for the node, derived from column names in the approved file

    Args:
        approved_file: The approved file to propose a node construction for
        proposed_label: The proposed label for constructed nodes (used as key in the construction plan)
        unique_column_name: The name of the column that will be used to uniquely identify constructed nodes
        proposed_properties: column names that should be imported as node properties

    Returns:
        dict: A dictionary containing metadata about the content.
                Includes a 'status' key ('success' or 'error').
                If 'success', includes a "node_construction" key with the construction plan for the node
                If 'error', includes an 'error_message' key.
                The 'error_message' may have instructions about how to handle the error.
    """
    #Sanity check
    search_results = search_file(approved_file, unique_column)
    if search_results['status'] == 'error':
        return search_results
    elif search_results[SEARCH_RESULTS]['metadata']['lines_found'] == 0:
        return tool_error(f"unique column: {unique_column} , not in approved file: {approved_file}")

    node_construction = {
        "construction_type": "node",
        "source_file": approved_file,
        "label": proposed_label,
        "unique_column_name": unique_column,
        "properties": propsed_properties
    }

    construction_plan = tool_context.state.get(PROPOSED_CONSTRUCTION_PLAN, {})
    construction_plan[proposed_label] = node_construction

    tool_context.state[PROPOSED_CONSTRUCTION_PLAN] = construction_plan

    return tool_success(PROPOSED_CONSTRUCTION_PLAN, node_construction)

def propose_relationship_construction(approved_file:str, proposed_label: str, from_node_label: str, from_node_column: str, 
    to_node_label:str, to_node_column: str, proposed_relationship_type:str, proposed_properties: list[str],tool_context: ToolContext) -> dict:
    """
    Propose a relationship construction for an approved file that supports the user goal.

    The construction will be added to the proposed construction plan dictionary under using proposed_relationship_type as the key.

    Args:
        approved_file: The approved file to propose a node construction for
        proposed_relationship_type: The proposed label for constructed relationships
        from_node_label: The label of the source node
        from_node_column: The name of the column within the approved file that will be used to uniquely identify source nodes
        to_node_label: The label of the target node
        to_node_column: The name of the column within the approved file that will be used to uniquely identify target nodes
        unique_column_name: The name of the column that will be used to uniquely identify target nodes

    Returns:
        dict: A dictionary containing metadata about the content.
                Includes a 'status' key ('success' or 'error').
                If 'success', includes a "relationship_construction" key with the construction plan for the node
                If 'error', includes an 'error_message' key.
                The 'error_message' may have instructions about how to handle the error.
    """

    #Sanity check
    search_results = search_file(approved_file, from_node_column)
    if search_results['status'] == 'error':
        return search_results
    elif search_results[SEARCH_RESULTS]['metadata']['lines_found'] == 0:
        return tool_error(f"from node unique column: {from_node_column} , not in present file: {approved_file}. Check the content of the file and reconsider the relationship.")

    #Sanity check
    search_results = search_file(approved_file, to_node_column)
    if search_results['status'] == 'error':
        return search_results
    elif search_results[SEARCH_RESULTS]['metadata']['lines_found'] == 0:
        return tool_error(f"to node unique column: {to_node_column} , not in present approved file: {approved_file}. Check the content of the file and reconsider the relationship.")

    construction_plan = tool_context.state.get(PROPOSED_CONSTRUCTION_PLAN, {})
    relationship_construction_rule = {
        "construction_type": "relationship",
        "source_file": approved_file,
        "relationship_type": proposed_relationship_type,
        "from_node_label": from_node_label,
        "from_node_column": from_node_column,
        "to_node_label": to_node_label,
        "to_node_column": to_node_column,
        "properties": proposed_properties
    }
    
    construction_plan[proposed_label] = relationship_construction_rule

    tool_context.state[PROPOSED_CONSTRUCTION_PLAN] = construction_plan

    return tool_success(PROPOSED_CONSTRUCTION_PLAN, relationship_construction_rule)


def remove_node_construction(node_label:str, tool_context:ToolContext) ->  dict:
    """
    Use this to remove a node from the construction plan.

    Args:
        node_label: The label of the node construction to remove
        tool_context: The tool context

    Returns:
        dict: A dictionary containing metadata about the content.
                Includes a 'status' key ('success' or 'error').
                If 'success', includes a 'node_construction_removed' key with the label of the removed node construction
                If 'error', includes an 'error_message' key.
                The 'error_message' may have instructions about how to handle the error.
    """
    construction_plan = tool_context.state.get(PROPOSED_CONSTRUCTION_PLAN, {})
    if node_label not in construction_plan:
        return tool_success("node construction rule not found. Removal not needed")
    
    del construction_plan[node_label]

    tool_context.state[PROPOSED_CONSTRUCTION_PLAN] = construction_plan

    return tool_success("node_construction_removed", node_label)

def remove_relationship_construction(relationship_type:str, tool_context:ToolContext) ->  dict:
    """
    Use this to remove a node from the construction plan.

    Args:
        node_label: The label of the node construction to remove
        tool_context: The tool context

    Returns:
        dict: A dictionary containing metadata about the content.
                Includes a 'status' key ('success' or 'error').
                If 'success', includes a 'node_construction_removed' key with the label of the removed node construction
                If 'error', includes an 'error_message' key.
                The 'error_message' may have instructions about how to handle the error.
    """
    construction_plan = tool_context.state.get(PROPOSED_CONSTRUCTION_PLAN, {})
    if relationship_type not in construction_plan:
        return tool_success("relationship construction rule not found. Removal not needed",relationship_type)
    
    construction_plan.pop(relationship_type)

    tool_context.state[PROPOSED_CONSTRUCTION_PLAN] = construction_plan

    return tool_success("node_construction_removed", relationship_type)

def get_proposed_construction_plan(tool_context: ToolContext) -> dict:
    """Get the proposed construction plan , a dictionary of sconstruction rules"""
    return tool_success(PROPOSED_CONSTRUCTION_PLAN, tool_context.state.get(PROPOSED_CONSTRUCTION_PLAN, {}))

APPROVED_CONSTRUCTION_PLAN = "approved_construction_plan"

def approve_construction_plan(tool_context:ToolContext) -> dict:
    """Approve the proposed construction plan, if there is one
    """

    if PROPOSED_CONSTRUCTION_PLAN not in tool_context.state:
        return tool_error("Proposed construction plan has not found. Propose a plan first")

    tool_context.state[APPROVED_CONSTRUCTION_PLAN] = tool_context.state.get(PROPOSED_CONSTRUCTION_PLAN)

    return tool_success(APPROVED_CONSTRUCTION_PLAN, tool_context.state.get(APPROVED_CONSTRUCTION_PLAN))

structured_schema_proposal_agent_tools = {
    get_approved_user_goal,get_approved_files, propose_node_construction, propose_relationship_construction,
    remove_node_construction,remove_relationship_construction,
    get_proposed_construction_plan, sample_file, search_file
}

def log_agent(callback_context: CallbackContext) -> None:
    print(f"\n## Entering Agent: {callback_context.agent_name}")

schema_proposal_agent = LlmAgent(
    name="schema_proposal_agent_v1",
    description="Proposes a knowledge graph schema based on the user goal and apporved file list",
    model=llm,
    instruction=proposal_agent_instruction,
    tools=structured_schema_proposal_agent_tools,
    before_agent_callback=log_agent
)



async def run_conversation():
    schema_proposal_caller = await make_agent_caller(schema_proposal_agent,{
        "feedback": "",
        "approved_user_goal": {
            "kind_of_graph": "supply chain analysis",
            "description": "A multi-level bill of materials for manufactured products, useful for root cause analysis.."
        },
        "approved_files": [
            'assemblies.csv', 
            'parts.csv', 
            'part_supplier_mapping.csv', 
            'products.csv', 
            'suppliers.csv'
        ]
    })
    print(f"State when session starts: {(await schema_proposal_caller.get_session()).state}")

    await schema_proposal_caller.call("How can these files be imported to construct the knowledge graph?")

    session_end = await schema_proposal_caller.get_session()

    print("\n-----\n")

    print("Session state: ", session_end.state)

    if 'proposed_construction_plan' in session_end.state:
        print("Proposed construction plan: ", session_end.state['proposed_construction_plan'])

async def main():
    await run_conversation()

if __name__ == "__main__":
    asyncio.run(main())
    


#Schema critic
critic_agent_role_and_goal = """
    You are an expert at knowledge graph schema creation with property graphs.
    Criticize the proposed schema for relevance to the user goal and approved files.
"""

critic_agent_hints = """
     Criticize the proposed schema for relevance and correctness:
    - Are unique identifiers actually unique? Use the 'search_file' tool to validate. Composite identifier are not acceptable.
    - Could any nodes be relationships instead? Double-check that unique identifiers are unique and not references to other nodes. Use the 'search_file' tool to validate
    - Can you manually trace through the source data to find the necessary information for anwering a hypothetical question?
    - Is every node in the schema connected? What relationships could be missing? Every node should connect to at least one other node.
    - Are hierarchical container relationships missing? 
    - Are any relationships redundant? A relationship between two nodes is redundant if it is semantically equivalent to or the inverse of another relationship between those two nodes.
"""

critic_agent_chain_of_thought_directions = """
Prepare for the task:
    - get the user goal using the 'get_approved_user_goal' tool
    - get the list of approved files using the 'get_approved_files' tool
    - get the construction plan using the 'get_proposed_construction_plan' tool
    - use the 'sample_file' and 'search_file' tools to validate the schema design

    Think carefully, using tools to perform actions and reconsidering your actions when a tool returns an error:
    1. Analyze each construction rule in the proposed construction plan.
    2. Use tools to validate the construction rules for relevance and correctness.
    3. If the schema looks good, respond with a one word reply: 'valid'.
    4. If the schema has problems, respond with 'retry' and provide feedback as a concise bullet list of problems.
"""

# combine all the prompt parts together
critic_agent_instruction = f"""
{critic_agent_role_and_goal}
{critic_agent_hints}
{critic_agent_chain_of_thought_directions}
"""

print(critic_agent_instruction)

schema_critic_tools = [
    get_approved_user_goal, get_approved_files, get_proposed_construction_plan,search_file,
    sample_file
]


CRITIC_NAME = "schema_critic_agent_v1"
schema_critic_agent = LlmAgent(
    name = CRITIC_NAME,
    description = "Criticizes the proposed schema relveance to the user goal and approved files and provides feedback",
    model = llm,
    instruction = critic_agent_instruction,
    tools = schema_critic_tools,
    output_key = "feedback",
    before_agent_callback = log_agent
)






    





