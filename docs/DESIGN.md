# OpsPilot design system: Green Liquid Glass

The review desk in `public/` is a vanilla HTML, CSS and JavaScript workbench. There is no build step
and no UI framework, so `vercel.json` and the Python servers keep serving the same four static files.

## Tokens

The canvas is deep pine and forest obsidian. Emerald, jade and mint-emerald sit on top as atmospheric
light, never as a blue or cyan wash.

| Role | Token | Use |
|---|---|---|
| Canvas | `--obsidian`, `--pine`, `--forest` | Page background and depth |
| Brand / safe | `--emerald`, `--jade`, `--mint` | Identity, approved states, cited sources |
| Warning | `--amber` | Flagged tickets and sensitive topics |
| Threat | `--coral` | Prompt-injection stops |
| Text | `--ink`, `--muted` | Primary and secondary copy, WCAG AA on glass |
| Editor | `--editor` | Neutral-dark reply field with high contrast |

Latencies, confidence percentages and eval scores use `font-variant-numeric: tabular-nums`.

## Glass layers

1. Atmosphere: fixed pine gradient with emerald and jade light catches.
2. Shell: frosted header with a 1px specular rim.
3. Workbench: queue, stage and sources panels (`backdrop-filter: blur() saturate()`).
4. Nested surfaces: message bubbles, source cards, knowledge tiles.
5. Controls: pills, the sliding glass lens, and the Approve & Send control.

`prefers-reduced-transparency` drops the blur and uses solid pine panels. `prefers-reduced-motion`
turns off lens slides, step arrivals and press scale.

## Layout

The desk opens on the queue and workspace. Status copy stays compact. Navigation and filters use a
sliding glass lens instead of wrapping marketing pills. The right-hand panel leads with **Sources
behind this draft**, then the decision path. Activity, Knowledge and Scores use the same glass
language with quiet page titles.

## Behaviour that did not change

Every existing API call, keyboard shortcut (`N`, `/`, `J`, `K`, `A`, `R`, `Escape`), approval
guardrail, acknowledgement checkbox and flag explanation is preserved. Customer text is still written
as text nodes, never parsed as HTML.
