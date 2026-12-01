import asyncio

import pytest

demo = pytest.importorskip("demo")


def test_chat_api_returns_answer_and_routing():
    result = asyncio.run(demo.chat_api([{"role": "user", "content": "Say hi"}], "balanced", 32))
    assert result["content"]
    assert result["provider"]
    assert result["mock"] is (result["provider"] == "mock")
    assert isinstance(result["attempts"], list)


def test_chat_api_rejects_bad_messages():
    assert "error" in asyncio.run(demo.chat_api([{"role": "bogus", "content": "x"}]))
    assert "error" in asyncio.run(demo.chat_api([]))


def test_chat_api_reports_unknown_tier():
    assert "error" in asyncio.run(demo.chat_api([{"role": "user", "content": "hi"}], "no-such-tier"))
