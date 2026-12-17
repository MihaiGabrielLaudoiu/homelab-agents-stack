from __future__ import annotations

from agentcore.config import Settings
from agentcore.ledger import Ledger
from agentcore.llm.base import AssistantTurn, ToolCall
from agentcore.llm.deepseek import DeepSeekClient, assistant_message


def make_client(tmp_path) -> DeepSeekClient:
    settings = Settings(
        deepseek_api_key="test",
        deepseek_base_url="http://localhost:1",
        model_main="deepseek-flash",
        model_deep="deepseek-v4-pro",
        daily_budget_usd=1.0,
        groq_api_key="",
        groq_base_url="",
        stt_model="",
        telegram_token_secretary="",
        telegram_token_finance="",
        telegram_token_sysadmin="",
        allowed_user_ids=frozenset(),
        firefly_url="",
        firefly_token="",
        data_dir=str(tmp_path),
        tz="Europe/Madrid",
    )
    return DeepSeekClient(settings, Ledger(str(tmp_path / "ledger.jsonl")))


def test_payload_never_sends_tool_choice(tmp_path):
    client = make_client(tmp_path)
    kwargs = client._build_kwargs(
        [{"role": "user", "content": "hola"}],
        [{"type": "function", "function": {"name": "f", "description": "", "parameters": {}}}],
        model="deepseek-flash",
        thinking=True,
        effort="high",
        max_tokens=None,
    )
    assert "tool_choice" not in kwargs
    assert kwargs["extra_body"]["thinking"]["type"] == "enabled"
    assert kwargs["extra_body"]["reasoning_effort"] == "high"


def test_thinking_disabled_has_no_effort(tmp_path):
    client = make_client(tmp_path)
    kwargs = client._build_kwargs(
        [{"role": "user", "content": "hola"}],
        None,
        model="deepseek-flash",
        thinking=False,
        effort="high",
        max_tokens=128,
    )
    assert kwargs["extra_body"]["thinking"]["type"] == "disabled"
    assert "reasoning_effort" not in kwargs["extra_body"]
    assert kwargs["max_tokens"] == 128


def test_reasoning_replayed_with_tools():
    turn = AssistantTurn(
        content="",
        reasoning="pienso",
        tool_calls=[ToolCall(id="1", name="f", arguments="{}")],
        raw_tool_calls=[{"id": "1", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
    )
    with_tools = assistant_message(turn, with_tools=True)
    assert with_tools["reasoning_content"] == "pienso"
    assert with_tools["tool_calls"]

    without_tools = assistant_message(turn, with_tools=False)
    assert "reasoning_content" not in without_tools
