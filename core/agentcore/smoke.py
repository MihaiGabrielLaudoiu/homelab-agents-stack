from __future__ import annotations

import json

from agentcore.config import Settings
from agentcore.ledger import Ledger
from agentcore.llm.deepseek import DeepSeekClient, assistant_message
from agentcore.tools import Registry


def add(a: int, b: int) -> int:
    return a + b


def main() -> int:
    settings = Settings.from_env()
    ledger = Ledger(f"{settings.data_dir}/ledger.jsonl")
    client = DeepSeekClient(settings, ledger)

    tools = Registry()
    tools.add(
        "add",
        "Suma dos enteros y devuelve el resultado.",
        {
            "type": "object",
            "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
            "required": ["a", "b"],
        },
        add,
    )

    messages = [
        {"role": "system", "content": "Eres un asistente breve. Usa las herramientas cuando haga falta."},
        {"role": "user", "content": "Suma 2 y 3 usando la herramienta y dime el resultado."},
    ]

    for _ in range(4):
        turn = client.complete(messages, tools=tools.specs(), effort="low")
        messages.append(assistant_message(turn, with_tools=True))
        if not turn.tool_calls:
            print("FINAL:", turn.content)
            print("USAGE:", json.dumps(client.last_usage, ensure_ascii=False))
            return 0
        for call in turn.tool_calls:
            output = tools.call(call.name, call.arguments)
            print(f"TOOL {call.name}({call.arguments}) -> {output}")
            messages.append({"role": "tool", "tool_call_id": call.id, "content": output})

    print("ERROR: sin respuesta final tras 4 turnos")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
