from google.adk.agents.invocation_context import InvocationContext
from google.adk.agents.base_agent import BaseAgent
from google.adk.agents import LoopAgent
from google.adk.events import Event, EventActions
from SchemaProposalAgentStructured import schema_proposal_agent, schema_critic_agent, log_agent
from AgentCaller import make_agent_caller
from typing import AsyncGenerator
import asyncio

class CheckStatusAndEscalate(BaseAgent):
    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        feedback = ctx.session.state.get("feedback","valid")
        should_stop = (feedback == "valid")
        yield Event(author = self.name, actions = EventActions(escalate = should_stop))

schema_refinement_loop = LoopAgent(
    name="schema_refinement_loop",
    description = "Analyzes approved files to propose a schema based on user intent and feedback",
    max_iterations = 2,
    sub_agents=[schema_proposal_agent, schema_critic_agent, CheckStatusAndEscalate(name="StopChecker")],
    before_agent_callback= log_agent
)

async def run_conversation():
    refinement_loop_caller = await make_agent_caller(schema_refinement_loop,{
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

    await refinement_loop_caller.call("How can these files be imported to construct the knowledge graph?")

    session_end = await refinement_loop_caller.get_session()

    print("\n-----\n")

    print("Session state: ", session_end.state)


async def main():
    await run_conversation()

if __name__ == "__main__":
    asyncio.run(main())