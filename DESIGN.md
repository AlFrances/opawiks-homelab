# Opawiks Homelab: design rules

A lively, product-style site built around **ocean panels**: big rounded blocks
in a deep-blue gradient with thin wave lines (echoing the logo), set on a calm
light or dark page. Pill buttons, large tight headlines, a bento grid of mixed
cards. Ocean panels look the same in light and dark mode. Every colour and size
lives as a token in `style.css`; pages use the token names, never raw values.

## Colour

| Token | Light | Dark | Used for |
|---|---|---|---|
| `--bg` | #f6f8fb | #090e18 | Page background |
| `--surface` | #ffffff | #0f1724 | Cards, panels, inputs on cards |
| `--surface-2` | #eef2f7 | #151f30 | Hover rows, icon tiles, tags, bar tracks |
| `--border` | #e2e8f0 | #1d2839 | Dividers and card edges |
| `--border-strong` | #cbd5e1 | #2b3a51 | Inputs, quiet buttons, hovered cards |
| `--text` | #0b1526 | #e8eef7 | Headings and main text |
| `--text-2` | #3f4d63 | #a8b5c8 | Body text, descriptions, menu links |
| `--text-3` | #56657a | #8391a7 | Labels, hints, small meta text |
| `--primary` | #1d64d8 | #2563eb | Filled buttons, the logo tile, bars, focus ring |
| `--link` | #1a5cc8 | #7fb1ff | Text links and link-coloured labels |
| `--primary-soft` | #e8f0fd | blue 14% | Selected toggles, icon tiles, focus glow |
| `--ocean` | navy to blue gradient | slightly deeper | Hero, page banners, closing band, the Jellyfin card |
| `--sky` / `--sky-text` | #e3eeff / #0b2d6b | #13254a / #cfe0ff | Light-blue bento cards |
| `--ink` | #0b1526 | #131d2f | The dark bento card, preview sidebar |
| Lime #c8f169 | same | same | Only the "Live" badge and live dots, never text on white |
| `--ok` / `--warn` / `--bad` | green / amber / red | brighter versions | Only for status: online, waiting, offline, errors |

Dark mode is chosen by the visitor's device first; the sun/moon button in the
header overrides it and is remembered (`localStorage.theme`). Body text keeps at
least 4.5:1 contrast in both themes.

## Typography

One family: **Manrope**, headings at weight 800 with tight letter spacing
(−0.03 to −0.045em). Geist Mono only for commands and addresses in `code`.

| Role | Size | Weight |
|---|---|---|
| Hero headline | 42–84px, fluid, second line in light blue #8fc2ff | 800 |
| Banner title (h1) | 40–68px, fluid | 800 |
| Section title (h2) | 22px (17–18px inside the dashboard) | 650 |
| Card title (h3) | 17–18px | 650 |
| Lead text | 17–18px | 400 |
| Body | 16px, line height 1.6 | 400 |
| Small / meta | 13–15px | 500–550 |

Headings use tight letter spacing (−0.025em). Lines stay under ~75 characters.

## Spacing and layout

- Content width `--container` 70rem, with 1.25rem side margins on phones.
- Spacing steps of 4px: 0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3, 4, 5rem.
- Sections are separated by a 1px `--border` line plus 3–5rem of space.
- Everything is left-aligned. Only the login card is centred.

## Shape and depth

- Radius: `--r-sm` 6px (small buttons, icon tiles), `--r` 10px (buttons, inputs),
  `--r-lg` 16px (cards and panels). Tags and status pills are fully round.
- One shadow, `--shadow`, used only in light mode on cards. Dark mode uses borders only.

## Components

- **Buttons**: all pill-shaped. `.button` (blue) and `.button-quiet` (outlined) on
  the page; on ocean panels `.pill-light` (white, with a round arrow badge) and
  `.pill-glass` (see-through). Hover darkens or lifts 1px; disabled is 50% opacity.
- **Ocean panels**: `.hero-panel`, `.banner`, `.cta-band`. 28px radius (22px on
  phones), wave lines from the shared `hero-waves` SVG.
- **Bento grid**: 3 columns (2 on tablets, 1 on phones); cards in white, `--sky`,
  `--ocean` or `--ink`, each with a label, a short headline and one sentence.
- **Header**: sticky flat bar. Logo left; links, theme switch, then one blue button
  last (Log in, or Open dashboard for the admin). On phones the logo, switch and
  button sit on top and the links wrap underneath.
- **Cards**: `--surface`, 1px border, `--r-lg`. Lists inside cards use dividers, not
  separate boxes.
- **Tags** (`.tape`): small round labels for skills and statuses.
- **Status dots** (`.led`): green online, red offline, amber waiting.
- **Inputs**: `--bg` fill, strong border, blue border plus soft ring on focus.
- **Footer**: one row, copyright left, GitHub / LinkedIn / CV links right.

## Icons and imagery

Simple line icons drawn inline as SVG, 1.7–2px stroke, `currentColor`, on a
small rounded tile. No emoji, no stock photos. Movie posters come from Jellyfin.
