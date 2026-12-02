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
from html import escape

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
API_TEAM = policy.team("api")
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


_api_gateway = _new_gateway()


async def chat_api(messages: list[dict], tier: str = "balanced", max_tokens: int = 256) -> dict:
    """JSON endpoint for other apps: OpenAI-style messages in, the answer and its routing out.

    ``mock`` is true when every model failed and the deterministic mock answered, so callers
    can treat that answer as unavailable instead of showing it as model output.
    """
    try:
        req = ChatRequest(
            model=tier,
            messages=[ChatMessage(**m) for m in messages],
            max_tokens=min(int(max_tokens), MAX_NEW_TOKENS),
        )
    except (TypeError, ValueError) as exc:
        return {"error": f"invalid request: {exc}"}
    try:
        adm = await _api_gateway.admit(API_TEAM, req)
        resp, _ = await _api_gateway.complete(adm)
    except GatewayError as exc:
        return {"error": f"{exc.status_code} {exc.code}: {exc.message}"}
    meta = resp.x_gateway
    return {
        "content": resp.choices[0].message.content,
        "served_model": meta.served_model,
        "provider": meta.provider,
        "fallback_used": meta.fallback_used,
        "attempts": meta.attempts,
        "mock": meta.provider == "mock",
        "latency_ms": meta.latency_ms,
    }


def health(gateway: Gateway) -> dict:
    report = gateway.health_report()
    return {
        name: {k: info[k] for k in ("status", "circuit", "error_rate", "p99_ms", "simulated_outage", "last_error")}
        for name, info in report.items()
    }


# One-line diagram: prompt -> gateway bus -> one feeder per model, in the tier's fallback order.
INK, GRAPHITE, LIVE, FAULT, HALF, MUTED = "#1b1f24", "#9aa0a8", "#1a7f37", "#c0392b", "#b7791f", "#5b616b"
MODEL_IDS = {p.name: p.model for p in policy.policy.providers}
QUOTA_MARKERS = ("quota", "zerogpu", "runs limit")
# Attempt records for models the gateway passed over without calling them.
SKIPPED = ("circuit", "not configured", "not admitted", "no longer available")


def _attempts_by_model(meta: dict | None) -> dict[str, list[str]]:
    seen: dict[str, list[str]] = {}
    for entry in (meta or {}).get("attempts", []):
        name, _, kind = entry.partition(": ")
        seen.setdefault(name, []).append(kind)
    return seen


def _out_of_gpu(report: dict) -> bool:
    return any(
        any(marker in str(info.get("last_error") or "").lower() for marker in QUOTA_MARKERS)
        for name, info in report.items()
        if name != "mock"
    )


def _feeder_state(name: str, info: dict, tried: list[str], served: str | None, meta: dict | None):
    circuit = info.get("circuit", "closed")
    if name == served:
        state = "SERVED"
        if meta and meta.get("latency_ms") is not None:
            state += f" · {meta['latency_ms'] / 1000:.1f} s"
        return LIVE, 5, "", state, False
    calls = [kind for kind in tried if not kind.startswith(SKIPPED)]
    if calls:
        state = f"failed · {calls[-1]}" + (f" · {len(calls)} tries" if len(calls) > 1 else "")
        if circuit == "half_open":  # the cooldown ended while the fallback was still answering
            state += " · now half-open"
        return FAULT, 3, ' stroke-dasharray="8 6"', state, True
    if circuit == "half_open":  # current breaker state wins over a skip recorded earlier in the request
        return HALF, 3, ' stroke-dasharray="3 5"', "circuit half-open · next call is a test", True
    if tried:
        return FAULT, 3, ' stroke-dasharray="8 6"', f"skipped · {tried[-1]}", True
    if circuit == "open":
        return FAULT, 3, ' stroke-dasharray="8 6"', "circuit OPEN", True
    return GRAPHITE, 2, "", "standby", False


def _svg(tier: str, rows: list[tuple], served: str | None, narrow: bool) -> str:
    row_h, top = (100, 80) if narrow else (82, 80)
    width = 340 if narrow else 640
    bus_x, feed_end = (44, 300) if narrow else (110, 370)
    brk_x = bus_x + (100 if narrow else 110)
    height = top + row_h * len(rows) + (-30 if narrow else 20)
    bus_top, bus_bottom = top - 18, top + row_h * (len(rows) - 1) + 18
    mid = (bus_top + bus_bottom) // 2
    live = served is not None
    caption = f"{tier} tier · fallback order" if narrow else f"ONE-LINE · {tier} tier · fallback order top to bottom"
    parts = [
        f'<svg class="{"dg-narrow" if narrow else "dg-wide"}" viewBox="0 0 {width} {height}" role="img" '
        f'aria-label="Routing diagram for the {escape(tier)} tier">',
        f'<text x="{8 if narrow else 24}" y="{24 if narrow else 30}" class="dg-cap">{escape(caption)}</text>',
        f'<line x1="{0 if narrow else 24}" y1="{mid}" x2="{bus_x}" y2="{mid}" stroke="{LIVE if live else GRAPHITE}" '
        f'stroke-width="{5 if live else 3}"/>',
        f'<rect x="{bus_x}" y="{bus_top}" width="10" height="{bus_bottom - bus_top}" fill="{INK}"/>',
    ]
    if not narrow:
        parts.append(f'<text x="24" y="{mid - 12}" class="dg-label">Prompt</text>')
        parts.append(f'<text x="84" y="{bus_bottom + 22}" class="dg-small">Gateway bus</text>')
    for i, (name, colour, width_px, dash, state, opened, tries, model, label) in enumerate(rows):
        y = top + i * row_h
        stroke = f'stroke="{colour}" stroke-width="{width_px}"{dash}'
        parts.append(
            f'<line x1="{bus_x + 10}" y1="{y}" x2="{brk_x}" y2="{y}" {stroke}/>'
            f'<line x1="{brk_x + 36}" y1="{y}" x2="{feed_end}" y2="{y}" {stroke}/>'
            f'<rect x="{brk_x}" y="{y - 18}" width="36" height="36" fill="{colour if name == served else "#ffffff"}" '
            f'stroke="{colour}" stroke-width="3"/>'
        )
        if opened:  # open breaker: the contact is thrown
            parts.append(
                f'<line x1="{brk_x + 6}" y1="{y + 12}" x2="{brk_x + 30}" y2="{y - 12}" '
                f'stroke="{colour}" stroke-width="3"/>'
            )
        for t in range(min(tries, 4)):  # one tick per attempt
            x = brk_x + 60 + t * 14
            parts.append(f'<line x1="{x}" y1="{y - 9}" x2="{x}" y2="{y + 9}" stroke="{FAULT}" stroke-width="2"/>')
        text_colour = INK if colour == GRAPHITE else colour
        sub_colour = MUTED if colour == GRAPHITE else colour
        weight = ' font-weight="700"' if name == served else ""
        if narrow:  # name above the feeder, state under it
            parts.append(
                f'<text x="{bus_x + 16}" y="{y - 26}" class="dg-label" style="fill:{text_colour}"{weight}>'
                f"{escape(label)}</text>"
                f'<text x="{bus_x + 16}" y="{y + 36}" class="dg-small" style="fill:{sub_colour}">{escape(state)}</text>'
            )
        else:
            parts.append(
                f'<text x="384" y="{y - 6}" class="dg-label" style="fill:{text_colour}"{weight}>{escape(label)}</text>'
                f'<text x="384" y="{y + 17}" class="dg-small" style="fill:{sub_colour}">{escape(state)}</text>'
                f'<text x="384" y="{y + 35}" class="dg-mono">{escape(model)}</text>'
            )
    parts.append("</svg>")
    return "".join(parts)


def diagram_html(tier: str, report: dict, meta: dict | None, down: list[str]) -> str:
    attempts = _attempts_by_model(meta)
    served = (meta or {}).get("provider")
    rows = []
    for name in policy.policy.tiers[tier]:
        tried = attempts.get(name, [])
        colour, width, dash, state, opened = _feeder_state(name, report.get(name, {}), tried, served, meta)
        label = f"{name} · switched off" if name in down else name  # on the name line, so the state never clips
        calls = sum(1 for kind in tried if not kind.startswith(SKIPPED))
        model = MODEL_IDS.get(name, "").split("/")[-1]
        rows.append((name, colour, width, dash, state, opened, calls, model, label))
    note = ""
    if served == "mock" and _out_of_gpu(report):
        note = (
            '<p class="dg-note"><b>Free GPU time ran out.</b> The models could not run, so the gateway fell back '
            "to its built-in mock. That is the self-healing working; sign in to Hugging Face or come back later "
            "for real model answers.</p>"
        )
    elif not meta:
        note = '<p class="dg-hint">Send a request to energize the line.</p>'
    svgs = _svg(tier, rows, served, narrow=False) + _svg(tier, rows, served, narrow=True)
    return f'<div class="dg">{svgs}{note}</div>'


def answer_html(meta: dict | None, text: str = "", error: str | None = None) -> str:
    if error:
        return f'<div class="card answer"><p class="card-head fault">{escape(error)}</p></div>'
    if not meta:
        return (
            '<div class="card answer"><p class="card-head muted">No request yet.</p>'
            '<p class="answer-text muted">The answer appears here.</p></div>'
        )
    model = MODEL_IDS.get(meta["provider"], meta.get("served_model", "")).split("/")[-1]
    via = ", via fallback" if meta.get("fallback_used") else ""
    return (
        f'<div class="card answer"><p class="card-head">{escape(meta["provider"])} ({escape(model)}) answered{via}</p>'
        f'<p class="answer-text">{escape(text)}</p></div>'
    )


def facts_html(meta: dict | None) -> str:
    if not meta:
        return '<div class="card mono muted">Routing facts appear here after a request.</div>'
    headers = meta.get("headers", {})
    usage = meta.get("usage", {})
    rows = [
        ("attempts", ", ".join(meta.get("attempts") or ["none"])),
        ("fallback_used", str(meta.get("fallback_used", False)).lower()),
        ("latency", f"{meta.get('latency_ms', 0):,.0f} ms"),
        ("tokens", f"{usage.get('prompt_tokens', 0)} in · {usage.get('completion_tokens', 0)} out"),
        ("cost", f"${meta.get('cost_usd', 0):.4f}"),
        ("rate limit left", f"{headers.get('X-RateLimit-Remaining-Requests', '?')} requests"),
    ]
    body = "".join(f"<div><span>{k}</span><b>{escape(str(v))}</b></div>" for k, v in rows)
    return f'<div class="card mono facts">{body}</div>'


async def send_request(prompt: str, tier: str, priority: str, down: list[str], request: gr.Request):
    gateway = gateway_for(request)
    if not prompt or not prompt.strip():
        report = health(gateway)
        empty = diagram_html(tier, report, None, down)
        return answer_html(None, error="Type a prompt first."), facts_html(None), empty, {}, report
    req = ChatRequest(model=tier, messages=[ChatMessage(role="user", content=prompt.strip())], priority=priority)
    try:
        adm = await gateway.admit(DEMO_TEAM, req)
        resp, headers = await gateway.complete(adm)
    except GatewayError as exc:
        report = health(gateway)
        error = f"Gateway error {exc.status_code} ({exc.code}): {exc.message}"
        return (
            answer_html(None, error=error),
            facts_html(None),
            diagram_html(tier, report, None, down),
            exc.headers,
            report,
        )
    details = resp.x_gateway.model_dump() | {"usage": resp.usage.model_dump(), "headers": headers}
    report = health(gateway)
    return (
        answer_html(details, resp.choices[0].message.content),
        facts_html(details),
        diagram_html(tier, report, details, down),
        details,
        report,
    )


def set_outages(down: list[str], tier: str, request: gr.Request):
    gateway = gateway_for(request)
    for cfg in LOCAL:
        gateway.faults.set(cfg.name, outage=cfg.name in down)
    if down:
        msg = f"Switched off: {', '.join(down)}. Send again: the gateway retries, opens the circuit, and moves on."
    else:
        msg = "All models back on. After the cooldown, one test request closes each open circuit."
    report = health(gateway)
    return msg, diagram_html(tier, report, None, down), report


def redraw(tier: str, down: list[str], request: gr.Request) -> str:
    return diagram_html(tier, health(gateway_for(request)), None, down)


async def run_probe(tier: str, down: list[str], request: gr.Request):
    gateway = gateway_for(request)
    await gateway.probe_all()
    report = health(gateway)
    return diagram_html(tier, report, None, down), report


THEME = gr.themes.Base(
    primary_hue="green",
    neutral_hue="stone",
    font=[gr.themes.GoogleFont("Public Sans"), "ui-sans-serif", "system-ui", "sans-serif"],
    font_mono=[gr.themes.GoogleFont("JetBrains Mono"), "ui-monospace", "monospace"],
    radius_size="none",
).set(
    body_background_fill="#f6f6f1",
    block_background_fill="#ffffff",
    block_border_color="#c9ccc4",
    block_title_text_weight="600",
    button_primary_background_fill=LIVE,
    button_primary_background_fill_hover="#156a2e",
    button_primary_text_color="white",
    checkbox_label_background_fill_selected=INK,
    checkbox_label_text_color_selected="white",
    block_shadow="none",
)

CSS = f"""
.gradio-container {{ max-width: 1240px !important; margin: 0 auto; }}
::selection {{ background: #cfe8d5; color: {INK}; }}
footer {{ display: none !important; }}
#mast {{ border-bottom: 2px solid {INK}; padding-bottom: 0.6rem; }}
#mast h1 {{ font-size: 1.7rem; font-weight: 800; letter-spacing: -0.01em; margin: 0; }}
#mast p {{ color: {MUTED}; margin: 0.25rem 0 0; max-width: 72ch; line-height: 1.5; }}
#mast a {{ color: {LIVE}; text-underline-offset: 2px; }}
.dg {{ background: #ffffff; border: 1px solid #c9ccc4; padding: 0.5rem 0.75rem 0.75rem; }}
.dg svg {{ width: 100%; height: auto; display: block; }}
.dg-narrow {{ display: none !important; }}
@media (max-width: 640px) {{
  .dg-wide {{ display: none !important; }}
  .dg-narrow {{ display: block !important; }}
}}
.dg-cap {{ font: 500 12px 'JetBrains Mono', monospace; fill: {MUTED}; }}
.dg-label {{ font: 600 18px 'Public Sans', sans-serif; fill: {INK}; }}
.dg-small {{ font: 500 14px 'Public Sans', sans-serif; fill: {MUTED}; }}
.dg-mono {{ font: 400 12px 'JetBrains Mono', monospace; fill: #8a9099; }}
.dg-note {{ border-top: 1px solid #c9ccc4; margin: 0.5rem 0 0; padding-top: 0.5rem;
  font-size: 0.9rem; line-height: 1.5; }}
.dg-hint {{ margin: 0.25rem 0 0; font-size: 0.85rem; color: {MUTED}; }}
.card {{ background: #ffffff; border: 1px solid #c9ccc4; padding: 0.75rem 0.9rem; }}
.card-head {{ margin: 0; font-weight: 700; color: {INK}; }}
.card-head.fault {{ color: {FAULT}; }}
.muted, .card-head.muted {{ color: {MUTED}; font-weight: 500; }}
.mono {{ font-family: 'JetBrains Mono', monospace; font-size: 12px; }}
.facts div {{ display: flex; justify-content: space-between; gap: 1rem; padding: 0.2rem 0;
  border-bottom: 1px solid #eceee8; }}
.facts span {{ color: {MUTED}; }}
.facts b {{ font-weight: 500; text-align: right; color: {INK}; }}
#mast ol {{ margin: 0.4rem 0 0; padding-left: 1.2rem; color: {INK}; line-height: 1.6; }}
.answer-text {{ margin: 0.5rem 0 0; white-space: pre-wrap; line-height: 1.55; color: {INK}; }}
.o4 {{ align-items: stretch !important; }}
.o4 > .fill {{ display: flex !important; flex-direction: column;
  align-self: stretch !important; height: auto !important; }}
.o4 > .fill > .html-container, .o4 > .fill .prose {{ flex: 1; display: flex; flex-direction: column; }}
.o4 > .fill .card {{ flex: 1; }}
@media (max-width: 640px) {{
  #main-row {{ flex-direction: column; }}
  #main-row > div {{ display: contents; }}
  .o1, .form:has(.o1) {{ order: 1; }} .o2 {{ order: 2; }} .o4 {{ order: 3; flex-direction: column; }}
  .o3, .form:has(.o3) {{ order: 4; }} .o5 {{ order: 5; }}
}}
.section {{ margin: 0.5rem 0 0; font-weight: 700; font-size: 0.95rem; }}
.section-sub {{ margin: 0.1rem 0 0; color: {MUTED}; font-size: 0.85rem; }}
"""

with gr.Blocks(title="Self-Healing LLM Gateway") as demo:
    gr.HTML(
        '<div id="mast"><h1>Self-Healing LLM Gateway</h1>'
        "<p>A real LLM gateway in front of three open-source models. "
        '<a href="https://github.com/osho-m/self-healing-llm-gateway" target="_blank" rel="noopener">'
        "Source on GitHub</a></p>"
        "<ol><li>Send a prompt.</li><li>Switch off the model that answered.</li>"
        "<li>Send again and watch the line reroute.</li></ol></div>"
    )
    with gr.Row(equal_height=False, elem_id="main-row"):
        with gr.Column(scale=4, min_width=300):
            prompt = gr.Textbox(
                label="Prompt",
                value="In two sentences, what does a circuit breaker do in a web service?",
                lines=3,
                elem_classes="o1",
            )
            tier = gr.Radio(["economy", "balanced", "premium"], value="balanced", label="Tier", elem_classes="o1")
            priority = gr.Radio(["realtime", "batch"], value="realtime", label="Priority", elem_classes="o1")
            send = gr.Button("Send through gateway", variant="primary", elem_classes="o1")
            gr.HTML(
                '<p class="section">Break a model</p>'
                '<p class="section-sub">Only your session is affected. Rate limits are shared by every visitor.</p>',
                elem_classes="o3",
            )
            outages = gr.CheckboxGroup(
                [cfg.name for cfg in LOCAL], label="Switch off", show_label=False, elem_classes="o3"
            )
            status = gr.Textbox(label="What is happening", interactive=False, lines=2, elem_classes="o3")
            probe = gr.Button("Run health check", variant="secondary", elem_classes="o3")
        with gr.Column(scale=7):
            initial = health(_new_gateway())
            diagram = gr.HTML(diagram_html("balanced", initial, None, []), elem_classes="o2")
            with gr.Row(equal_height=True, elem_classes="o4"):
                served_by = gr.HTML(answer_html(None), elem_classes="fill")
                facts = gr.HTML(facts_html(None), elem_classes="fill")
            with gr.Accordion("Raw routing, retries and usage (JSON)", open=False, elem_classes="o5"):
                metadata = gr.JSON(show_label=False)
            with gr.Accordion("Raw model health and circuit state (JSON)", open=False, elem_classes="o5"):
                health_view = gr.JSON(show_label=False, value=initial)
    # The UI events stay out of the public API: `chat` below is the one documented endpoint, and an
    # API client calling the UI handlers with missing inputs only produced tracebacks in the Space logs.
    send.click(
        send_request,
        inputs=[prompt, tier, priority, outages],
        outputs=[served_by, facts, diagram, metadata, health_view],
        api_visibility="private",
    )
    outages.change(
        set_outages, inputs=[outages, tier], outputs=[status, diagram, health_view], api_visibility="private"
    )
    tier.change(redraw, inputs=[tier, outages], outputs=diagram, api_visibility="private")
    probe.click(run_probe, inputs=[tier, outages], outputs=[diagram, health_view], api_visibility="private")
    gr.api(chat_api, api_name="chat")


if __name__ == "__main__":
    demo.launch(theme=THEME, css=CSS)
