"""Hugging Face Space entrypoint: the gateway in front of three open-source models.

All three models run inside this Space on ZeroGPU (config/policy.space.yml):
  economy  -> SmolLM2-1.7B-Instruct
  balanced -> Qwen2.5-1.5B-Instruct
  premium  -> Phi-3.5-mini-instruct
Each tier falls back to the other two models, then to a deterministic mock.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict

import gradio as gr

from app.audit import AuditLog
from app.errors import GatewayError
from app.gateway import Gateway
from app.observability import Metrics
from app.policy import PolicyManager
from app.providers.local import LocalGeneration, register_local_model
from app.schemas import ChatMessage, ChatRequest
from app.stores import MemoryStore

log = logging.getLogger("demo")

policy = PolicyManager("config/policy.space.yml")
DEMO_TEAM = policy.team("demo")
LOCAL = [p for p in policy.policy.providers if p.kind == "local"]  # provider configs, in policy order
MAX_NEW_TOKENS = 256
MAX_SESSIONS = 256

try:  # Present only on Hugging Face ZeroGPU hardware.
    import spaces
except ImportError:
    spaces = None

if spaces is not None:
    # ZeroGPU: models are placed on "cuda" at startup; a real GPU is attached only while a
    # @spaces.GPU function runs.
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    _loaded = {}
    for cfg in LOCAL:
        try:
            tokenizer = AutoTokenizer.from_pretrained(cfg.model)
            model = AutoModelForCausalLM.from_pretrained(cfg.model, dtype=torch.bfloat16).to("cuda")
        except Exception:  # one model failing to load must not take the others down
            log.exception("could not load %s; the gateway will skip it", cfg.model)
            continue
        _loaded[cfg.model] = (tokenizer, model)

    @spaces.GPU(duration=20)  # seconds of GPU reserved per call; counts against the visitor's quota
    def _run(model_id: str, messages: list[dict[str, str]], max_tokens: int) -> LocalGeneration:
        tokenizer, model = _loaded[model_id]
        inputs = tokenizer.apply_chat_template(
            messages, add_generation_prompt=True, return_dict=True, return_tensors="pt"
        ).to("cuda")
        output = model.generate(**inputs, max_new_tokens=min(max_tokens, MAX_NEW_TOKENS), do_sample=False)
        prompt_len = inputs["input_ids"].shape[-1]
        new_tokens = output[0][prompt_len:]
        text = tokenizer.decode(new_tokens, skip_special_tokens=True).strip()
        return LocalGeneration(text=text, prompt_tokens=int(prompt_len), completion_tokens=int(new_tokens.shape[-1]))

    for cfg in [c for c in LOCAL if c.model in _loaded]:
        register_local_model(cfg.model, lambda messages, max_tokens, m=cfg.model: _run(m, messages, max_tokens))
else:
    log.warning("no ZeroGPU runtime: the local models are skipped and the mock answers")


# One gateway per browser session, so one visitor's outage switches and circuit state never
# affect another. The least recently used sessions are evicted.
#
# Rate limits and the daily budget live in ONE store shared by every session, so they cap the
# whole Space. Opening a new tab cannot reset them. The store is in memory: a restart resets it.
_shared_store = MemoryStore()
_sessions: OrderedDict[str, Gateway] = OrderedDict()
# Gradio runs sync handlers in worker threads and async ones on the event loop.
_sessions_lock = threading.Lock()


def _new_gateway() -> Gateway:
    return Gateway(policy, _shared_store, Metrics(), AuditLog(None))


def gateway_for(request: gr.Request | None) -> Gateway:
    key = getattr(request, "session_hash", None) or "local"
    with _sessions_lock:
        gateway = _sessions.get(key)
        if gateway is None:
            gateway = _sessions[key] = _new_gateway()
            if len(_sessions) > MAX_SESSIONS:
                _sessions.popitem(last=False)
        else:
            _sessions.move_to_end(key)
    return gateway


def health(gateway: Gateway) -> dict:
    report = gateway.health_report()
    return {
        name: {k: info[k] for k in ("status", "circuit", "error_rate", "p99_ms", "simulated_outage", "last_error")}
        for name, info in report.items()
    }


async def send_request(prompt: str, tier: str, priority: str, request: gr.Request) -> tuple[str, str, dict, dict]:
    gateway = gateway_for(request)
    if not prompt or not prompt.strip():
        return "Type a prompt first.", "", {}, health(gateway)
    req = ChatRequest(model=tier, messages=[ChatMessage(role="user", content=prompt.strip())], priority=priority)
    try:
        adm = await gateway.admit(DEMO_TEAM, req)
        resp, headers = await gateway.complete(adm)
    except GatewayError as exc:
        return f"Gateway error {exc.status_code} ({exc.code}): {exc.message}", "none", exc.headers, health(gateway)
    meta = resp.x_gateway
    served = f"{meta.provider} ({meta.served_model})" + (", via fallback" if meta.fallback_used else "")
    details = meta.model_dump() | {"usage": resp.usage.model_dump(), "headers": headers}
    return resp.choices[0].message.content, served, details, health(gateway)


def set_outages(down: list[str], request: gr.Request) -> tuple[str, dict]:
    gateway = gateway_for(request)
    for cfg in LOCAL:
        gateway.faults.set(cfg.name, outage=cfg.name in down)
    if down:
        msg = f"Simulated outage: {', '.join(down)}. Requests retry, the circuit opens, and the next model serves."
    else:
        msg = "All models restored. After the cooldown, one test request closes each open circuit."
    return msg, health(gateway)


async def run_probe(request: gr.Request) -> dict:
    gateway = gateway_for(request)
    await gateway.probe_all()
    return health(gateway)


THEME = gr.themes.Base(
    primary_hue="blue",
    neutral_hue="slate",
    font=[gr.themes.GoogleFont("Inter"), "ui-sans-serif", "system-ui", "sans-serif"],
    font_mono=[gr.themes.GoogleFont("JetBrains Mono"), "ui-monospace", "monospace"],
    radius_size="sm",
).set(block_title_text_weight="600", button_primary_text_color="white")

CSS = """
.gradio-container { max-width: 1180px !important; margin: 0 auto; }
#intro { max-width: 72ch; }
#intro h1 { letter-spacing: -0.02em; margin-bottom: 0.25rem; }
#intro p, #intro li { line-height: 1.55; }
.section-title h3 { margin: 0.25rem 0 0; font-size: 0.95rem; }
.section-title p { margin: 0.15rem 0 0; color: var(--body-text-color-subdued); font-size: 0.875rem; }
#served-by textarea { font-weight: 600; }
::selection { background: #bfdbfe; color: #0f172a; }
footer { display: none !important; }
"""

with gr.Blocks(title="Self-Healing LLM Gateway") as demo:
    gr.Markdown(
        """
# Self-Healing LLM Gateway
Every request passes through the gateway: it checks your rate limit, picks a model for your tier,
retries short failures, and moves to the next model when one is down.

1. Send the prompt and note which model answers.
2. Under **Break a model**, tick that model.
3. Send again. The gateway retries, opens the circuit, and another model answers.

Three open-source models run here on a shared GPU: SmolLM2-1.7B (economy), Qwen2.5-1.5B (balanced)
and Phi-3.5-mini (premium). The first request can take a few seconds while a GPU attaches.
[Source on GitHub](https://github.com/osho-m/self-healing-llm-gateway)
""",
        elem_id="intro",
    )
    with gr.Row(equal_height=False):
        with gr.Column(scale=2):
            with gr.Group():
                gr.Markdown("### Request", elem_classes="section-title", padding=True)
                prompt = gr.Textbox(
                    label="Prompt",
                    value="In two sentences, what does a circuit breaker do in a web service?",
                    lines=4,
                )
                with gr.Row():
                    tier = gr.Dropdown(["balanced", "economy", "premium"], value="balanced", label="Tier")
                    priority = gr.Radio(["realtime", "batch"], value="realtime", label="Priority")
            send = gr.Button("Send through gateway", variant="primary")
            with gr.Group():
                gr.Markdown(
                    "### Break a model\nOnly your session is affected. Rate limits are shared by every visitor.",
                    elem_classes="section-title",
                    padding=True,
                )
                outages = gr.CheckboxGroup([cfg.name for cfg in LOCAL], label="Simulate an outage of")
                status = gr.Textbox(label="What is happening", interactive=False, lines=2)
            probe = gr.Button("Run health check", variant="secondary")
        with gr.Column(scale=3):
            served_by = gr.Textbox(label="Served by", interactive=False, elem_id="served-by")
            answer = gr.Textbox(label="Response", lines=6, interactive=False)
            with gr.Accordion("Routing, retries and usage", open=True):
                metadata = gr.JSON(show_label=False)
            with gr.Accordion("Model health and circuit state", open=True):
                health_view = gr.JSON(show_label=False, value=health(_new_gateway()))
    send.click(send_request, inputs=[prompt, tier, priority], outputs=[answer, served_by, metadata, health_view])
    outages.change(set_outages, inputs=outages, outputs=[status, health_view])
    probe.click(run_probe, outputs=health_view)


if __name__ == "__main__":
    demo.launch(theme=THEME, css=CSS)
