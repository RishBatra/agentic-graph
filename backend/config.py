"""
config.py - one place that prepares the environment BEFORE any agent is imported.

Why this file exists
--------------------
The agents (in ./Agents) and the helper package (neo4j_for_adk) read their settings
from environment variables *at import time*:
    - neo4j_for_adk creates the Neo4j driver from NEO4J_URI / NEO4J_USERNAME / ...
    - each agent reads DEEPSEEK_API_KEY when it builds its LLM
So we must load the settings first, and only then import the agents.

Where settings come from (first match wins):
    1. Real environment variables (already set in the shell)
    2. Streamlit secrets (.streamlit/secrets.toml locally, or the "Secrets" box on Streamlit Cloud)
    3. The local .env file
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Important folders
# ---------------------------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parent.parent       # .../Agentic Graph
AGENTS_DIR = PROJECT_ROOT / "Agents"                        # the ADK agents
CONSTRUCTION_DIR = PROJECT_ROOT / "Construction Plan Setup" # kg_builder.py, entity_resolution.py
DEFAULT_DATA_DIR = AGENTS_DIR / "data"                      # CSV + markdown source files

# Every setting the app needs. Used for secrets copying and for the "settings check" in the UI.
SETTING_NAMES = [
    "DEEPSEEK_API_KEY",   # LLM for every agent
    "GEMINI_API_KEY",     # embeddings for review chunks (kg_builder.py)
    "NEO4J_URI",
    "NEO4J_USERNAME",
    "NEO4J_PASSWORD",
    "NEO4J_DATABASE",
    "NEO4J_IMPORT_DIR",   # optional: folder with the source files
]

_already_setup = False


def _copy_streamlit_secrets_into_env() -> None:
    """If we are running inside Streamlit and secrets exist, expose them as env variables.
    Outside Streamlit (e.g. tests) this silently does nothing."""
    try:
        import streamlit as st
        secrets = dict(st.secrets)  # raises if there is no secrets file at all
    except Exception:
        return
    for name in SETTING_NAMES:
        if name in secrets and not os.getenv(name):
            os.environ[name] = str(secrets[name])


def setup_environment() -> None:
    """Load settings and make the agent folders importable. Safe to call many times."""
    global _already_setup
    if _already_setup:
        return

    # 1 + 2: environment variables already set win, then Streamlit secrets
    _copy_streamlit_secrets_into_env()
    # 3: .env fills anything still missing (load_dotenv never overrides existing values)
    load_dotenv(PROJECT_ROOT / ".env")

    # Trusted certificates for encrypted connections (Neo4j Aura uses neo4j+s://).
    # Python on Windows reads the Windows certificate store, which may not have newer root
    # certificates yet (Aura's chain ends at "SSL.com TLS RSA Root CA 2022"), giving
    # "CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain".
    # certifi ships an up-to-date list of trusted roots, so point Python at it.
    if not os.getenv("SSL_CERT_FILE"):
        try:
            import certifi
            os.environ["SSL_CERT_FILE"] = certifi.where()
        except ImportError:
            pass

    # The data folder: use NEO4J_IMPORT_DIR only if it really exists, otherwise Agents/data.
    # (FileSuggestionAgent and the schema agents look for files in this folder.)
    import_dir = (os.getenv("NEO4J_IMPORT_DIR") or "").strip()
    if not import_dir or not os.path.isdir(import_dir):
        os.environ["NEO4J_IMPORT_DIR"] = str(DEFAULT_DATA_DIR)

    # The agent modules import each other with plain "from tools import ..." statements,
    # so their folders have to be on sys.path, exactly like when you run them directly.
    for folder in (PROJECT_ROOT, AGENTS_DIR, CONSTRUCTION_DIR):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))

    # Windows consoles default to cp1252; the agents print emoji / unicode.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    _already_setup = True


def get_data_dir() -> Path:
    """Folder that holds the CSV and markdown files the agents work with."""
    setup_environment()
    return Path(os.environ["NEO4J_IMPORT_DIR"])


def missing_settings() -> list[str]:
    """Names of required settings that are empty (NEO4J_IMPORT_DIR is optional)."""
    setup_environment()
    return [n for n in SETTING_NAMES if n != "NEO4J_IMPORT_DIR" and not (os.getenv(n) or "").strip()]
