# OpsPilot design system: Green Liquid Glass

The review desk in `public/` is a vanilla HTML, CSS and JavaScript workbench. There is no build step
and no UI framework, so `vercel.json` and the Python servers keep serving the same four static files.

## Six-step green system

The palette is the dark-green scale from the approved reference board. It stays unmistakably green:
obsidian pine, forest, jade and pale mint, never a blue or cyan wash.

| Step | Hex | Role |
|---|---|---|
| Canvas | `#051F20` | Deepest obsidian pine page background |
| Base | `#0B2B26` | Dark forest surface behind glass |
| Panel | `#163832` | Elevated pine glass cards |
| Active | `#235347` | Jade pill highlight and sliding lens |
| Sage | `#8EB69B` | Secondary mint accent and supporting text |
| Pale mint | `#DAF1DE` | Highlights, active indicators, primary CTA fill |

Primary actions use a `#DAF1DE` to `#8EB69B` pill with `#051F20` text. Flagged tickets stay amber.
Prompt-injection warnings stay crimson coral. Both remain WCAG AA on the dark canvas.

Latencies, confidence percentages and eval scores use `font-variant-numeric: tabular-nums`.

## Glass and lighting

1. Atmosphere: fixed `#051F20` canvas with soft sage and pale-mint light catches.
2. Shell: a floating frosted pill navigation bar with a 1px specular rim at `rgba(218, 241, 222, 0.14)`.
3. Workbench: queue, stage and sources panels in elevated pine glass, with a top-edge inner sheen and a quiet corner glow.
4. Nested surfaces: message bubbles, source cards, knowledge tiles.
5. Controls: pills, the sliding jade lens, and the pale-mint Approve & Send control.

`prefers-reduced-transparency` drops the blur and uses solid forest panels. `prefers-reduced-motion`
turns off lens slides, step arrivals and press scale.

## Layout and type

The desk opens on the queue and workspace. Status copy stays compact. The brand uses a single
serif-italic *Pilot* for editorial emphasis. Navigation and filters keep the sliding glass lens.
The right-hand panel leads with **Sources behind this draft**, then the decision path. Activity,
Knowledge and Scores use the same glass language with quiet page titles.

## Behaviour that did not change

Every existing API call, keyboard shortcut (`N`, `/`, `J`, `K`, `A`, `R`, `Escape`), approval
guardrail, acknowledgement checkbox and flag explanation is preserved. Customer text is still written
as text nodes, never parsed as HTML.
