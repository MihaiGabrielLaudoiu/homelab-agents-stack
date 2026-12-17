from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict
    fn: Callable[..., Any]


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def add(
        self,
        name: str,
        description: str,
        parameters: dict,
        fn: Callable[..., Any],
    ) -> None:
        self._tools[name] = Tool(name, description, parameters, fn)

    def specs(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in self._tools.values()
        ]

    def call(self, name: str, arguments_json: str) -> str:
        tool = self._tools.get(name)
        if tool is None:
            return json.dumps({"error": f"herramienta desconocida: {name}"})
        try:
            arguments = json.loads(arguments_json or "{}")
            result = tool.fn(**arguments)
        except Exception as exc:  # tool output is fed back to the model, not raised
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"})
        return json.dumps(result, ensure_ascii=False, default=str)
