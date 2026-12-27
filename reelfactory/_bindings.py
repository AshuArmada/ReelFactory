"""Dependency ports supplied by the package composition root."""
from collections.abc import Callable

activate_workspace: Callable
script_writer: Callable
preflight_dependencies: Callable
langfuse_config: Callable
inception_writer: Callable
