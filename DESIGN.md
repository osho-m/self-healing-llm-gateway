# Design

The One-Line Diagram: every request in the Space demo is drawn as an electrical one-line diagram. The prompt feeds a gateway bus; each model in the tier's fallback order is a feeder with its own circuit breaker. The feeder that served is energized green, failed feeders run dashed red with an open breaker and one tick per attempt, a half-open circuit is amber, standby feeders are graphite. The world lends type, palette, density and this one signature move; controls stay standard Gradio components.

## Palette

| Token | Value | Job |
| --- | --- | --- |
| `paper` | `#f6f6f1` | Page ground (drafting paper) |
| `surface` | `#ffffff` | Diagram, cards, blocks |
| `ink` | `#1b1f24` | Text, gateway bus, masthead rule, selected radio and checkbox |
| `muted` | `#5b616b` | Secondary text, labels |
| `rule` | `#c9ccc4` | Block and card borders |
| `rule-soft` | `#eceee8` | Fact row dividers |
| `live` | `#1a7f37` | Served feeder, prompt line, Send button, links |
| `fault` | `#c0392b` | Failed feeder, open breaker, attempt ticks, gateway errors |
| `half` | `#b7791f` | Half-open circuit |
| `standby` | `#9aa0a8` | Idle feeder |

State is carried by line weight and dash as well as colour: served 5px solid, failed 3px dashed 8/6, half-open 3px dashed 3/5, standby 2px solid.

## Type

- UI: Public Sans (Google Fonts). Machine facts and the diagram caption: JetBrains Mono.
- Masthead 1.7rem/800. Diagram labels 18px/600, state 14px, model ids 12px mono. Facts 12px mono.

## Components

- **Masthead**: title, one line with the source link, three numbered steps, 2px ink rule below.
- **Controls column**: prompt, tier radio, priority radio, Send through gateway, Break a model switches with status text, Run health check.
- **Diagram**: wide SVG on desktop (labels right of each feeder, model id under), narrow SVG below 640px (name above the feeder, state under it). Hint before the first request; an honest note when the free GPU ran out and the mock answered.
- **Answer card**: "{model} ({id}) answered, via fallback" with the response text; equal height with the facts card.
- **Facts card**: attempts, fallback_used, latency, tokens, cost, rate limit left.
- **Raw JSON**: routing and health in closed accordions.

## Layout

Max 1240px. Controls 4 : output 7 columns on desktop. On phones: prompt, tier, priority and Send, then the diagram, the answer and facts, then Break a model and the raw JSON. Square corners, no shadows.
