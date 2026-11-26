from tools import get_approved_user_goal
from typing import List
from litellm.vector_store_files.main import retrieve
import logging
import os
from pathlib import Path
from itertools import islice
import asyncio
from google.adk.agents import Agent
# import adk for groq
from google.adk.sessions import InMemorySessionService
from google.adk.runners import Runner
from google.adk.models.lite_llm import LiteLlm
from google.genai import types
from typing import Optional, Dict, Any
from dotenv import load_dotenv, find_dotenv
from AgentCaller import make_agent_caller, get_neo4j_import_dir, get_gemini_api_key, get_groq_api_key
from neo4j_for_adk import graphdb , tool_success, tool_error
from google.adk.tools.tool_context import ToolContext
from AgentCaller import get_deepseek_api_key

import warnings
warnings.filterwarnings("ignore")

import logging 
logging.basicConfig(level = logging.CRITICAL)

# initialize Gemini model via LiteLlm
llm = LiteLlm(
    model="deepseek/deepseek-chat",
    api_key=get_deepseek_api_key()
)

#Test call
# print(llm.llm_client.completion(
#     model=llm.model,
#     messages=[{"role":"user", "content":"Hello, are you ready?"}],
#     tools=[],
#     api_key=get_groq_api_key()
# ))
 
print("\n MODEL READY TO USE\n")

file_suggestion_agent_role_and_goal = """
    You are a constructive critic reviewing a list of files. Your goal is to suggest relevant files
    for constructing a knowledge graph.
    """
file_suggestion_agent_task = """
    **Task:**
    Review the file list for relevance to the kind of graph and description specified in the approved user goal. 

    For any file that you're not sure about, use the 'sample_file' tool to get 
    a better understanding of the file contents. 

    Only consider structured data files like CSV or JSON.

    Prepare for the task:
    - use the 'get_approved_user_goal' tool to get the approved user goal
    """
file_suggestion_agent_chain_of_thought_instructions = """
    Think carefully, repeating these steps until finished:
    1. list available files using the 'list_available_files' tool
    2. evaluate the relevance of each file, then record the list of suggested files using the 'set_suggested_files' tool
    3. use the 'get_suggested_files' tool to get the list of suggested files
    4. ask the user to approve the set of suggested files
    5. If the user has feedback, go back to step 1 with that feedback in mind
    6. If approved, use the 'approve_suggested_files' tool to record the approval
    """

file_suggestion_agent_instructions = f"""
    {file_suggestion_agent_role_and_goal}
    {file_suggestion_agent_task}
    {file_suggestion_agent_chain_of_thought_instructions}
    """

ALL_AVAILABLE_FILES = "all_available_files"

def list_available_files(tool_context:ToolContext) -> dict:
    f"""Lists files available for knowledge graph construction.
    All files are relative to the import directory.

    Returns:
        dict: A dictionary containing metadata about the content.
                Includes a 'status' key ('success' or 'error').
                If 'success', includes a {ALL_AVAILABLE_FILES} key with list of file names.
                If 'error', includes an 'error_message' key.
                The 'error_message' may have instructions about how to handle the error.
    """

    import_dir = Path(get_neo4j_import_dir())

    file_names = [str(x.relative_to(import_dir))
                 for x in import_dir.rglob("*")
                 if x.is_file()]

    tool_context.state[ALL_AVAILABLE_FILES] = file_names

    return tool_success(ALL_AVAILABLE_FILES, file_names)

def sample_file(file_path:str, tool_context: ToolContext) -> dict:
    """Samples a files to understand its contents.
        Treats any file as text and reads upto maximum of 100 lines.

        Args:
        file_path: file to sample, relative to import directory
        toolContext: ToolContext object

        Returns:
        dict: A dictionary containing metadata about the content,
            along with a sampling of the file.
            Includes a 'status' key ('success' or 'error').
            If 'success', includes a 'content' key with textual file content.
            If 'error', includes an 'error_message' key.
    """

    if Path(file_path).is_absolute():
        return tool_error("File path must be relative to the import directory. Make sure the file is from the list of available files")
    
    import_dir = Path(get_neo4j_import_dir())

    full_path_to_file = import_dir / file_path

    if not full_path_to_file.exists():
        return tool_error(f"File does not exsist in import directory: {file_path}")

    try:
        with open(full_path_to_file,'r',encoding='utf-8') as file:
            #Read 100 lines
            lines = list(islice(file, 100))
            content = ''.join(lines)
            return tool_success("content",content)
    except Exception as e:
        return tool_error(f"Error reading or processing file {file_path}: {e}")

SUGGESTED_FILES = "suggested_files"

def set_suggested_files(files_list:List[str] , tool_context:ToolContext )-> Dict:
    """ This tool is used to set suggested files into the tool context
    Args:
        files_list: A list of files selected by agent
        tool_Context: ToolContext object

    Returns:
        A dictionary containing metadata about the content.
        Includes a 'status' key which can be 'success' or 'failure'
        If error comes, itincludes as 'error message' key,
        which will have instructions on how to oprocess when an error is encountered
    """
      
    tool_context.state[SUGGESTED_FILES] = files_list

    return tool_success(SUGGESTED_FILES, tool_context.state[SUGGESTED_FILES])

def get_suggested_files(tool_context:ToolContext) -> Dict[str,Any]:
    """This tool is used to get suggested files.

    Args:
        tool_context:ToolContext object

    Returns:
        Dict[str, Any]: A dictionary containing list of suggested files
        returns 'error' or 'success'
        If 'success', includes a {SUGGESTED_FILES} key with list of file names.
        If 'error', includes an 'error_message' key.
    """
    return tool_success(SUGGESTED_FILES, tool_context.state[SUGGESTED_FILES])

APPROVED_FILES = "approved_files"

def approve_suggested_files(tool_context:ToolContext) -> Dict[str, Any]:
    """This tool gets the suggested files from state and sets them as approved files.
    If suggested files are not in state then return error.
    """

    if SUGGESTED_FILES not in tool_context.state:
        return tool_error("Suggested files have not been set, set suggested files by using the set_suggested_files tool first")
    
    tool_context.state[APPROVED_FILES] = tool_context.state[SUGGESTED_FILES]
    
    return tool_success(APPROVED_FILES, tool_context.state[APPROVED_FILES])

files_suggestion_agent_tools = [get_approved_user_goal, list_available_files, sample_file,
                                set_suggested_files,get_suggested_files, approve_suggested_files]

# Agent creation
file_suggestion_agent = Agent(
    name="file_suggestion_agent_v1",
    model = llm,
    description = "Helps the user select files to import",
    instruction=file_suggestion_agent_instructions,
    tools = files_suggestion_agent_tools,
)

print(f"Agent '{file_suggestion_agent.name}' created.")



async def run_conversation():
    file_suggestion_agent_caller = await make_agent_caller(file_suggestion_agent,{
    "approved_user_goal":{
        "kind_of_graph": "Supply Chain analysis",
        "descriptions": "A multi-level bill of materials for manufactured products, useful for root cause analysis."
    }
    })
    print(f"State when session starts: {(await file_suggestion_agent_caller.get_session()).state}")

    await file_suggestion_agent_caller.call("What files can we use for import? Give me a list")

    await file_suggestion_agent_caller.call("Approved")


    session_end = await file_suggestion_agent_caller.get_session()

    print("\n-----\n")

    print("Available files: ", session_end.state[ALL_AVAILABLE_FILES])

    print("Suggested files: ", session_end.state[SUGGESTED_FILES])

async def main():
    await run_conversation()

if __name__ == "__main__":
    asyncio.run(main())





    






