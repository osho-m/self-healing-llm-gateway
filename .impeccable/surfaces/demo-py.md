---
version: 1
slug: "demo-py"
primary_target: "demo.py"
related_targets: []
---

## Scope

The Hugging Face Space demo (`demo.py`). Mode: Operate. Audience: recruiters opening the Space from a resume; they must see a failover happen within a minute.

## Direction contract

THESIS: Each request is drawn as a live electrical one-line diagram: prompt, gateway bus, one feeder per model in the tier's fallback order, each with its circuit breaker shown closed, open or half-open. Refuses the KPI-card ops dashboard.

OWN-WORLD: Drafting-paper ground (#f6f6f1), ink #1b1f24, energized green #1a7f37 for the served path and the Send button, fault red #c0392b for failed feeders and open breakers, amber #b7791f for half-open, graphite #9aa0a8 for standby. Public Sans for UI, JetBrains Mono for machine facts. Square corners, hairline borders, no shadows.

STORY: Visitor sends a prompt and sees which feeder lit up; ticks that model under Break a model, sends again, and watches the red dashed feeder with retry ticks while the next feeder lights green; the facts box and raw JSON explain the attempts. When free GPU time runs out, the mock feeder lights and a plain note says so.

FIRST VIEWPORT: Title rule across the top. Left column: prompt, tier and priority radios, Send through gateway, Break a model switches with status. Right column: the one-line diagram owning the top, then the answer card and the facts box side by side; raw routing and health JSON in accordions below.

FORM: One-Line Diagram, position 3 of 7 on my ordered list (assigned by the roll); seed:b7314ea72f15c06e.

Signature move: the one-line diagram with breaker symbols; state carried by line weight and dash as well as colour.

FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance

## Constraints

Gradio 6 components; styling via theme and CSS passed to launch(). Keep break-a-model toggles, raw routing and health JSON, tier and priority controls, and an honest note when the mock answered.
