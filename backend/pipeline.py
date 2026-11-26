"""
pipeline.py - chains the agents together, step by step, and carries their results forward.

How the agents hand work to each other
--------------------------------------
Each ADK agent keeps its results in *session state* (a dict). For example the user intent
agent's 'approve_perceived_user_goal' tool writes state["approved_user_goal"].
The next agent reads that key with a tool like 'get_approved_user_goal'.

Your agents' own __main__ demos do exactly this by hand:
    session_end = await caller_1.get_session()
    caller_2 = await make_agent_caller(next_agent, session_end.state)

This class does the same thing, so a UI (or a test) can drive the whole flow:

    step       agent(s)                                   writes to state
    ---------  -----------------------------------------  ---------------------------------
    goal       user_intent_agent             (chat)       approved_user_goal
    files      file_suggestion_agent         (chat)       approved_files  (CSV files)
    schema     schema_refinement_loop        (one run)    proposed_construction_plan, feedback
               + user clicks approve                      approved_construction_plan
    domain     graph_builder (no LLM)                     -> Neo4j domain graph
    reviews    user picks markdown files                  review files
    entities   ner_schema_agent              (chat)       approved_entities
    facts      relevant_fact_agent           (chat)       approved_fact_types
    subject    kg_builder + entity_resolution             -> Neo4j subject graph + links

Then the Q&A agent (qa_agent.py) answers questions over everything that was built.
"""

import copy
from typing import Callable, Dict, List, Optional

from backend.config import setup_environment, get_data_dir

setup_environment()

from AgentCaller import make_agent_caller
from backend.async_runner import run_async
from backend import graph_builder

# Plain agent modules, imported exactly as they are.
from UserIntentAgent import user_intent_agent
from FileSuggestionAgent import file_suggestion_agent
from SchemaAgentFeedbackLoop import schema_refinement_loop
from SchemaProposalAgentUnstructured import ner_schema_agent, relevant_fact_agent
from backend.qa_agent import qa_agent, CYPHER_LOG

# The state key each chat step must produce before the user can move on
STEP_DONE_KEY = {
    "goal": "approved_user_goal",
    "files": "approved_files",
    "entities": "approved_entities",
    "facts": "approved_fact_types",
}

STEP_AGENT = {
    "goal": user_intent_agent,
    "files": file_suggestion_agent,
    "entities": ner_schema_agent,
    "facts": relevant_fact_agent,
}


# ===========================================================================
# One chat with one agent
# ===========================================================================
class AgentChat:
    """A conversation with a single agent: its AgentCaller plus the visible message history."""

    def __init__(self, agent, initial_state: dict):
        # make_agent_caller (from Agents/AgentCaller.py) creates a session holding initial_state
        self.caller = run_async(make_agent_caller(agent, copy.deepcopy(initial_state)))
        self.messages: List[Dict[str, str]] = []  # [{"role": "user"|"assistant", "content": "..."}]

    def send(self, text: str) -> str:
        self.messages.append({"role": "user", "content": text})
        reply = run_async(self.caller.call(text))
        self.messages.append({"role": "assistant", "content": reply})
        return reply

    def state(self) -> dict:
        """The agent's current session state (includes everything its tools wrote)."""
        return dict(run_async(self.caller.get_session()).state)


# ===========================================================================
# The whole construction flow
# ===========================================================================
class KnowledgeGraphPipeline:
    def __init__(self):
        self.state: dict = {}                     # shared results, passed from agent to agent
        self.chats: Dict[str, AgentChat] = {}     # one chat per conversational step
        self.csv_files: List[str] = []            # approved structured files (files step)
        self.review_files: List[str] = []         # approved markdown files (reviews step)
        self.schema_reply: str = ""               # last text reply of the schema loop

    # ----- conversational steps: goal, files, entities, facts -----------------
    def _state_for(self, step: str) -> dict:
        """State handed to a new agent. 'approved_files' means CSVs for the schema agents
        but markdown files for the NER/fact agents, so pick the right list."""
        state = copy.deepcopy(self.state)
        if step in ("entities", "facts"):
            state["approved_files"] = list(self.review_files)
        elif self.csv_files:
            state["approved_files"] = list(self.csv_files)
        return state

    def chat(self, step: str, text: str) -> str:
        """Send a user message to the agent of `step` and merge its results into self.state."""
        if step not in self.chats:
            self.chats[step] = AgentChat(STEP_AGENT[step], self._state_for(step))
        chat = self.chats[step]
        reply = chat.send(text)

        agent_state = chat.state()
        # copy every key the agent produced, except the per-step 'approved_files' trick above
        for key, value in agent_state.items():
            if key == "approved_files" and step != "files":
                continue
            self.state[key] = value
        if step == "files" and "approved_files" in agent_state:
            self.csv_files = list(agent_state["approved_files"])
        return reply

    def messages(self, step: str) -> List[Dict[str, str]]:
        return self.chats[step].messages if step in self.chats else []

    def is_done(self, step: str) -> bool:
        if step == "files":
            return bool(self.csv_files)
        if step == "schema":
            return "approved_construction_plan" in self.state
        if step == "reviews":
            return bool(self.review_files)
        return STEP_DONE_KEY.get(step) in self.state

    def restart_step(self, step: str) -> None:
        """Forget a step's conversation and result so it can be redone."""
        self.chats.pop(step, None)
        key = STEP_DONE_KEY.get(step)
        if key:
            self.state.pop(key, None)
        if step == "files":
            self.csv_files = []

    # ----- schema step: proposal agent + critic agent in a loop ---------------
    def propose_schema(self, user_feedback: str = "") -> str:
        """Run the schema refinement loop (proposal agent <-> critic agent, max 2 rounds).
        Optional user_feedback is put into state['feedback'], which the proposal agent's
        instruction reads via its {feedback} placeholder."""
        state = self._state_for("schema")
        state["feedback"] = user_feedback
        caller = run_async(make_agent_caller(schema_refinement_loop, state))
        self.schema_reply = run_async(caller.call(
            "How can these files be imported to construct the knowledge graph?"))
        result = dict(run_async(caller.get_session()).state)
        self.state["proposed_construction_plan"] = result.get("proposed_construction_plan", {})
        self.state["feedback"] = result.get("feedback", "")
        self.state.pop("approved_construction_plan", None)  # a new proposal needs a new approval
        return self.schema_reply

    def approve_schema(self) -> None:
        """Same as approve_construction_plan() in SchemaProposalAgentStructured.py: copy proposed -> approved.
        (That tool is not given to any agent there, so the user approves with a button instead.)"""
        plan = self.state.get("proposed_construction_plan")
        if not plan:
            raise ValueError("No proposed construction plan yet. Run the schema step first.")
        self.state["approved_construction_plan"] = copy.deepcopy(plan)

    # ----- build the domain graph ---------------------------------------------
    def build_domain_graph(self, log: Callable[[str], None] = print) -> None:
        plan = self.state.get("approved_construction_plan")
        if not plan:
            raise ValueError("Approve a construction plan first.")
        graph_builder.construct_domain_graph(plan, log=log)
        self.state["domain_graph_built"] = True

    # ----- unstructured part ----------------------------------------------------
    @staticmethod
    def available_review_files() -> List[str]:
        """Markdown files in the data folder (relative paths, forward slashes)."""
        data_dir = get_data_dir()
        return sorted(p.relative_to(data_dir).as_posix() for p in data_dir.rglob("*.md"))

    def set_review_files(self, files: List[str]) -> None:
        self.review_files = list(files)
        # entities/facts were based on the old file list, so they must be redone
        for step in ("entities", "facts"):
            self.restart_step(step)

    def build_subject_graph(self, log: Callable[[str], None] = print) -> None:
        """Extract entities from reviews, link them to the domain graph, add the vector index."""
        if not self.review_files:
            raise ValueError("Choose review files first.")
        for key in ("approved_entities", "approved_fact_types"):
            if key not in self.state:
                raise ValueError(f"'{key}' missing. Finish the entities and facts steps first.")
        entity_schema = graph_builder.make_review_entity_schema(
            self.state["approved_entities"], self.state["approved_fact_types"])
        log(f"Entity schema: {entity_schema}")

        # one file at a time, so we can report progress between files
        for i, file_name in enumerate(self.review_files, start=1):
            log(f"[{i}/{len(self.review_files)}] extracting from {file_name} ...")
            run_async(graph_builder.extract_from_review_file(file_name, entity_schema))

        graph_builder.resolve_entities(log=log)
        graph_builder.create_chunk_vector_index(log=log)
        self.state["subject_graph_built"] = True


# ===========================================================================
# Question answering
# ===========================================================================
class GraphQA:
    """A multi-turn conversation with the Q&A agent."""

    def __init__(self):
        self.chat = AgentChat(qa_agent, {})
        self.cypher_per_answer: List[list] = []  # Cypher queries used for each answer

    def ask(self, question: str) -> Dict[str, object]:
        before = len(self.chat.state().get(CYPHER_LOG, []))
        answer = self.chat.send(question)
        queries = self.chat.state().get(CYPHER_LOG, [])[before:]
        self.cypher_per_answer.append(queries)
        return {"answer": answer, "queries": queries}
