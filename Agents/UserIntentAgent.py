import logging
import os
import asyncio
from google.adk.agents import Agent
# import adk for groq
from google.adk.sessions import InMemorySessionService
from google.adk.runners import Runner
from google.adk.models.lite_llm import LiteLlm
from google.genai import types
from typing import Optional, Dict, Any
from dotenv import load_dotenv, find_dotenv
from AgentCaller import make_agent_caller, get_deepseek_api_key
from neo4j_for_adk import graphdb , tool_success, tool_error
from google.adk.tools.tool_context import ToolContext

import warnings
warnings.filterwarnings("ignore")

import logging 
logging.basicConfig(level = logging.CRITICAL)

# DeepSeek (hosted) model, same as the other agents, so this works on Streamlit Cloud too.
llm = LiteLlm(
    model="deepseek/deepseek-chat",
    api_key=get_deepseek_api_key()
)

# Previous local Ollama model, kept for reference:
# llm = LiteLlm(
#     model="ollama/qwen3:4b",
#     api_base="http://localhost:11434",
#     extra_body={"think": False}  # disable Qwen3 thinking mode
# )

# Test call disabled: it ran on every import and crashed when the model was unreachable.
# print(llm.llm_client.completion(
#     model=llm.model,
#     messages=[{"role":"user", "content":"Hello, are you ready?"}],
#     tools=[],
# ))

print("\n MODEL READY TO USE\n")

# define the role and goal for the user intent agent
agent_role_and_goal = """
    You are an expert at knowledge graph uses cases,
    your primary goal is to help the user come up with a knowledge graph use case.
"""

# give the agent some hints about what to say
agent_conversational_hints = """
    If the user is unsure what to do, make some suggestions based on classic use cases like:
    - social network involving friends, family, or professional relationships
    - logistics network with suppliers, customers, and partners
    - recommendation system with customers, products, and purchase patterns
    - fraud detection over multiple accounts with suspicious patterns of transactions
    - pop-culture graphs with movies, books, or music    
"""
#Describe agent output
agent_output_definition = """
    Your output should be strictly in form of 2 components:
    - kind_of_graph: at most 4 words describing the graph, example 'social network' or 'USA frieght logistics'
    - description: a few sentences about the intention of the graph, for example "A dynamic routing and delivery system for cargo." or "Analysis of product dependencies and supplier alternatives."
"""

# specify the steps the agent should follow
agent_chain_of_thought_directions = """
    Think carefully and collaborate with the user:
    1. Understand the user's goal, which is a kind_of_graph with description
    2. Ask clarifying questions as needed
    3. When you think you understand their goal, use the 'set_perceived_user_goal' tool to record your perception
    4. Present the perceived user goal to the user for confirmation
    5. If the user agrees, use the 'approve_perceived_user_goal' tool to approve the user goal. This will save the goal in state under the 'approved_user_goal' key.

    IMPORTANT: Only call tools from this exact list: 'set_perceived_user_goal', 'approve_perceived_user_goal'. Do not invent or use any other tool names.
"""

# combine all the instruction components into one complete instruction...
complete_agent_instruction = f"""
{agent_role_and_goal}
{agent_conversational_hints}
{agent_output_definition}
{agent_chain_of_thought_directions}
"""

print(complete_agent_instruction)


PERCIEVED_USER_GOAL = 'perceived_user_goal'

def set_perceived_user_goal(kind_of_graph: str, graph_description: str, tool_context: ToolContext):
    """Sets the perceived user's goal, including the kind of graph and its description.
    
    Args:
        kind_of_graph: 2-3 word definition of the kind of graph, for example "recent US patents"
        graph_description: a single paragraph description of the graph, summarizing the user's intent
    """
    user_goal_data = {"kind_of_graph":kind_of_graph, "grapgh description": graph_description}
    tool_context.state[PERCIEVED_USER_GOAL] = user_goal_data
    return tool_success(PERCIEVED_USER_GOAL, user_goal_data)

APPROVED_USER_GOAL = "approved_user_goal"

def approve_perceived_user_goal(tool_context: ToolContext):
    """Upon approval from user, will record the perceived user goal as the approved user goal.
    
    Only call this tool if the user has explicitly approved the perceived user goal.
    """
    if PERCIEVED_USER_GOAL not in tool_context.state:
        return tool_error("perceived_user_goal not set. Set perceived user goal first, or ask clarifying questions if you are unsure.")
    
    tool_context.state[APPROVED_USER_GOAL] = tool_context.state[PERCIEVED_USER_GOAL]

    return tool_success(APPROVED_USER_GOAL, tool_context.state[APPROVED_USER_GOAL])

user_intent_agent_tools = [set_perceived_user_goal, approve_perceived_user_goal]

user_intent_agent = Agent(
    name = "user_intent_agent_v1",
    model = llm,
    description="Helps the user ideate on a knowledge graph use case",
    instruction=complete_agent_instruction,
    tools=user_intent_agent_tools,
)

print(f"Agent '{user_intent_agent.name}' created.")

async def run_conversation():
    agent_caller = await make_agent_caller(user_intent_agent)
    print(f"State when session starts: {(await agent_caller.get_session()).state}")
    await agent_caller.call("I'd like a graph of my codebase")

    if PERCIEVED_USER_GOAL not in (await agent_caller.get_session()).state:
        await agent_caller.call("I want to create a clear cut dependency graph of which code file depends on which file so I can debug complex flows easily")
    
    await agent_caller.call("Approve the goal", True)

async def main():
    await run_conversation()

if __name__ == "__main__":
    asyncio.run(main())

