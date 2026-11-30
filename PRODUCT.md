# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Recruiters and interviewers who open the live Hugging Face Space from a resume link. They give it about a minute and must see the self-healing happen: a model breaks, the gateway retries, the circuit opens, and another model answers. Secondary: engineers who expand the routing details.

## Product Purpose

A multi-tenant LLM gateway that enforces per-team rate limits and budgets and fails over between models. The Space demo runs three open-source models (SmolLM2, Qwen2.5, Phi-3.5) on ZeroGPU behind the real gateway code. Success: the visitor watches a failover happen and understands it.

## Positioning

The demo is the real gateway, not a mock-up: the same admission, retry, circuit-breaker and fallback code that the 117 tests cover, running against real models.

## Operating Context

- Gradio 6 app (`demo.py`), served as a Hugging Face Space on free ZeroGPU.
- Each visitor gets their own gateway (outage switches and circuit state per session); rate limits are shared.
- When the visitor's free GPU time runs out, models fail with a quota error and the gateway falls back to a built-in mock.

## Capabilities and Constraints

- UI stays in Gradio: redesign through theme, CSS and layout of standard Gradio components.
- Controls: prompt, tier (economy, balanced, premium), priority (realtime, batch), Send, per-model outage switches, health check.
- Outputs: served-by model, response text, routing/retries/usage JSON, per-model health and circuit JSON, outage status text.

## Brand Commitments

- Name: Self-Healing LLM Gateway.
- Must keep: the break-a-model toggles, the raw routing and health JSON, tier and priority controls, and an honest statement when the free GPU ran out and the mock answered.

## Evidence on Hand

- Benchmarks: 2.5 to 4.7 ms p99 overhead at 100 RPS; 630 RPS max with zero errors; 83 to 463 RPS after the HTTP client fix (`docs/benchmarks.md`).
- 117 tests on Python 3.11 to 3.13. No users or testimonials exist; none may be invented.

## Product Principles

- Show the mechanism, not a claim: the failover must be visible.
- Honest about degradation: never hide that the mock answered.
- One-minute comprehension for a non-specialist.
