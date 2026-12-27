"""Optional text-only LangChain bridge. Provider clients own retries and telemetry."""
import os
from dataclasses import asdict
from typing import Any

# Set before importing either LangChain or LangGraph (LangSmith caches settings).
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["LANGCHAIN_TRACING"] = "false"

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langsmith import tracing_context
from pydantic import Field

from .base import LLMRequest


class ReelChatModel(BaseChatModel):
    client: Any = Field(exclude=True, repr=False)
    disable_streaming: bool = True

    @property
    def _llm_type(self):
        return "reelfactory"

    def invoke(self, *args, **kwargs):
        with tracing_context(enabled=False):
            return super().invoke(*args, **kwargs)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if stop or any(not isinstance(message.content, str) for message in messages):
            raise ValueError("Only plain text prompts without stop sequences are supported.")
        request = LLMRequest("\n\n".join(m.content for m in messages),
                             schema=kwargs.get("schema"), temperature=kwargs.get("temperature", 0.9))
        result = self.client.complete(request)
        usage = result.usage
        counts = None
        if usage.input_tokens is not None and usage.output_tokens is not None:
            counts = dict(input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                          total_tokens=usage.input_tokens + usage.output_tokens)
            if usage.reasoning_tokens is not None:
                counts["output_token_details"] = {"reasoning": usage.reasoning_tokens}
        message = AIMessage(content=result.text, usage_metadata=counts, response_metadata={
            "finish_reason": result.finish_reason, "model_name": result.model,
            "provider": result.provider, "usage": asdict(usage),
        })
        return ChatResult(generations=[ChatGeneration(message=message)])
