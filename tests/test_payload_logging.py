"""`log_payloads` adds messages + response to the "request served" log line (for eval-miner)."""

import logging

import pytest

from tests.conftest import policy_dict


async def _serve(policy_file, *, log_payloads, streaming, content="what is 2 + 2?"):
    from app.audit import AuditLog
    from app.gateway import Gateway
    from app.observability import Metrics
    from app.policy import PolicyManager
    from app.schemas import ChatMessage, ChatRequest
    from app.stores import MemoryStore

    manager = PolicyManager(policy_file(policy_dict()))
    gw = Gateway(manager, MemoryStore(), Metrics(), AuditLog(None), log_payloads=log_payloads)
    req = ChatRequest(
        model="balanced", messages=[ChatMessage(role="user", content=content)], max_tokens=16, stream=streaming
    )
    adm = await gw.admit(manager.policy.teams[0], req)
    if streaming:
        _, body = await gw.stream(adm)
        async for _ in body:
            pass
    else:
        resp, _ = await gw.complete(adm)
        return resp.choices[0].message.content
    return None


def _served(caplog):
    recs = [r for r in caplog.records if r.getMessage() == "request served"]
    assert len(recs) == 1
    return recs[0]


@pytest.mark.parametrize("streaming", [False, True])
async def test_payloads_logged_when_enabled(policy_file, caplog, streaming):
    caplog.set_level(logging.INFO, logger="app.gateway")
    answer = await _serve(policy_file, log_payloads=True, streaming=streaming)
    rec = _served(caplog)
    assert rec.messages == [{"role": "user", "content": "what is 2 + 2?"}]
    assert rec.response  # non-empty text from the mock provider
    if answer is not None:
        assert rec.response == answer


async def test_payloads_off_by_default_and_capped(policy_file, caplog):
    caplog.set_level(logging.INFO, logger="app.gateway")
    await _serve(policy_file, log_payloads=False, streaming=False)
    rec = _served(caplog)
    assert not hasattr(rec, "messages") and not hasattr(rec, "response")

    caplog.clear()
    await _serve(policy_file, log_payloads=True, streaming=False, content="x" * 20_000)
    assert len(_served(caplog).messages[0]["content"]) == 8000


def test_setting_defaults_off():
    from app.settings import Settings

    assert Settings(environment="test").log_payloads is False


def test_payloads_require_json_logging():
    from pydantic import ValidationError

    from app.settings import Settings

    with pytest.raises(ValidationError, match="requires GATEWAY_LOG_JSON"):
        Settings(environment="test", log_payloads=True, log_json=False)
    assert Settings(environment="test", log_payloads=True, log_json=True).log_payloads is True
