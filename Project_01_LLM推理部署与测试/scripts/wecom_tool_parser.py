"""Normalize Qwen's CLI argument array to the official tool's object schema."""

import json

from vllm.entrypoints.openai.tool_parsers.abstract_tool_parser import ToolParserManager
from vllm.entrypoints.openai.tool_parsers.hermes_tool_parser import Hermes2ProToolParser


@ToolParserManager.register_module("wecom-hermes")
class WecomHermesToolParser(Hermes2ProToolParser):
    def extract_tool_calls(self, model_output, request):
        result = super().extract_tool_calls(model_output, request)
        for call in result.tool_calls:
            if call.function.name != "wecom-cli":
                continue
            try:
                args = json.loads(call.function.arguments)
            except ValueError:
                continue
            if isinstance(args, list) and all(isinstance(value, str) for value in args):
                call.function.arguments = json.dumps({"args": args}, ensure_ascii=False)
        return result
