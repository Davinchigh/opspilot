# OpsPilot design system: matte charcoal dashboard

The review desk in `public/` is a vanilla HTML, CSS and JavaScript workbench. There is no build step
and no UI framework, so `vercel.json` and the Python servers keep serving the same four static files.

## Tokens

The canvas is neutral obsidian and charcoal. Color is used only for status.

| Role | Token | Use |
|---|---|---|
| Canvas | `#09090B` / `#0B0B0C` | Page background |
| Card | `#111113` / `#141416` | Sidebar, queue, stage, tables |
| Hover / active | `#1A1A1E` | Nav selection, row hover, filter press |
| Hairline | `#232326` / `rgba(255,255,255,0.08)` | Card borders and dividers |
| Text | `#FAFAFA` | Primary copy |
| Secondary | `#A1A1AA` | Supporting copy |
| Muted | `#71717A` | Labels, when contrast still holds |
| Positive | `#22C55E` / `#10B981` | Ready, pass, approved |
| Warning | amber | Flagged tickets and sensitive topics |
| Threat | coral / red | Prompt-injection and high-risk alerts |

Primary actions are high-contrast white or zinc buttons. Latencies, confidence percentages and eval
scores use `font-variant-numeric: tabular-nums`.

## Layout

A persistent left sidebar, about 232px wide on desktop, holds the brand, a search trigger, grouped
navigation and a live queue card. The workspace on the right opens with a quiet page header. Desk,
Activity, Knowledge and Scores sit in matte cards with hairline borders and generous spacing.

On narrower viewports the sidebar stacks above the workspace. Filter controls use a two-by-two grid
so every pill stays fully visible at 1440×900.

`prefers-reduced-motion` turns off press scale and step arrivals.

## Behaviour that did not change

Every existing API call, keyboard shortcut (`N`, `/`, `J`, `K`, `A`, `R`, `Escape`), approval
guardrail, acknowledgement checkbox and flag explanation is preserved. `⌘K` / `Ctrl+K` also focuses
search. Customer text is still written as text nodes, never parsed as HTML.
