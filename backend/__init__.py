"""
backend - everything the web app needs, with no Streamlit code inside.

    config.py        load settings (.env / Streamlit secrets) and make ./Agents importable
    async_runner.py  run async ADK agents from synchronous code
    graph_builder.py write the approved plans into Neo4j
    qa_agent.py      the question-answering agent (text -> Cypher -> answer)
    pipeline.py      chains all agents together step by step

Keeping this separate from the UI means you can test or reuse it from a plain script.
"""
