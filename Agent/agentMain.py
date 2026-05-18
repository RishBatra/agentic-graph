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
from AgentCaller import make_agent_caller
from neo4j_for_adk import graphdb
from google.adk.tools.tool_context import ToolContext

import warnings
warnings.filterwarnings("ignore")

import logging 
logging.basicConfig(level = logging.CRITICAL)

# initialize Ollama (local) model
llm = LiteLlm(
    model="ollama/qwen3:4b",
    api_base="http://localhost:11434",
    extra_body={"think": False}  # disable Qwen3 thinking mode
)

#Test call
print(llm.llm_client.completion(
    model=llm.model,
    messages=[{"role":"user", "content":"Hello, are you ready?"}],
    tools=[],
    api_base="http://localhost:11434",
    extra_body={"think": False}  # disable Qwen3 thinking mode
))

print("\n MODEL READY TO USE\n")

# create say hello tool
def say_hello(person_name: str, tool_context: ToolContext) -> dict:
    """Formats a welcome message to a named person. 

    Args:
        person_name (str): the name of the person saying hello

    Returns:
        dict: A dictionary containing the results of the query.
              Includes a 'status' key ('success' or 'error').
              If 'success', includes a 'query_result' key with an array of result rows.
              If 'error', includes an 'error_message' key.
    """
    tool_context.state['person_name'] = person_name
    print("\ntool context state: ", tool_context.state['person_name'])
    return graphdb.send_query("RETURN 'Hello to you, ' + $person_name AS reply",
    {
        "person_name": person_name
    })

print("Hello and goodbye tools defined")


def say_goodbye(tool_context: ToolContext) -> dict:
    '''Provides a simple farewell message'''
    person_name = tool_context.state.get('person_name','stranger')
    return graphdb.send_query("RETURN 'Goodbye, ' + $person_name + ',  from Cypher' AS farewell",{
        'person_name': person_name
    })

greeting_subagent = Agent(
    model=llm,
    name = "greeting_subagent_v1",
    instruction = "You are the Greeting Agent. Your ONLY task is to provide a friendly greeting to the user. "
                "Use the 'say_hello' tool to generate the greeting. "
                "If the user provides their name, make sure to pass it to the tool. "
                "Do not engage in any other conversation or tasks.",
    description = "Handles simple greetings and hellos using the 'say_hello' tool.",
    tools=[say_hello],
)

print(f"✅ Agent '{greeting_subagent.name}' created.")

farewell_subagent = Agent(
    model=llm,
    name = "farewell_subagent_v1",
    instruction = "You are the Farewell Agent. Your ONLY task is to provide a polite goodbye message. "
                "Use the 'say_goodbye' tool when the user indicates they are leaving or ending the conversation "
                "(e.g., using words like 'bye', 'goodbye', 'thanks bye', 'see you'). "
                "Do not perform any other actions.",
    description = "Handles simple farewells and goodbyes using the 'say_goodbye' tool.",
    tools=[say_goodbye],
)

print(f"✅ Agent '{farewell_subagent.name}' created.")

root_agent = Agent(
    name="friendly_agent_team_v1",
    model=llm,
    description="The main coordinator agent. Delegates greetings/farewells to specialists.",
    instruction="""You are the main Agent coordinating a team. Your primary responsibility is to be friendly.
 
                You have specialized sub-agents: 
                1. 'greeting_agent': Handles simple greetings like 'Hi', 'Hello'. Delegate to it for these. 
                2. 'farewell_agent': Handles simple farewells like 'Bye', 'See you'. Delegate to it for these. 

                Analyze the user's query. If it's a greeting, delegate to 'greeting_agent'. 
                If it's a farewell, delegate to 'farewell_agent'. 
                
                For anything else, respond appropriately or state you cannot handle it.
                """,
    tools=[],
    sub_agents=[greeting_subagent, farewell_subagent]
)

print(f"✅ Root Agent '{root_agent.name}' created. witbh sub agents: {[sa.name for sa in root_agent.sub_agents]}")


# start the conversation
async def main():
    root_agent_caller = await make_agent_caller(root_agent)
    session = await root_agent_caller.get_session()
    print(f"Initial State: {session.state}")

    await run_conversation(root_agent_caller)

    final_session = await root_agent_caller.get_session()
    print(f"Final Session State: {final_session.state}")

# You can now call the agent:
async def run_conversation(root_agent_caller):
    while True:
        user_query = input("You: ")
        if user_query.lower() == "exit":
            break
        response = await root_agent_caller.call(user_query)
        print(f"Agent: {response}")
    
if __name__ == "__main__":
    asyncio.run(main())
