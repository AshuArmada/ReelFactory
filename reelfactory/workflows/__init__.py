"""LangGraph orchestration workflows."""


def load_script_writer():
    """Load the optional graph writer when a caller enables it."""
    import langchain_core  # noqa: F401
    import langgraph  # noqa: F401

    from .script_graph import write_script

    return write_script
