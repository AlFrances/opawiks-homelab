# Opawiks Homelab: design rules

The look comes straight from the three Opawiks logos: a night-indigo background,
neon cyan and magenta cables, pink for films and games, and a mint "port light"
for anything online. Big **night panels** (hero and page banners) hold the logos
and look the same in light and dark mode. Every colour and size is a token in
`style.css`; pages use the token names, never raw values.

## Logos and where they go

| Logo | Used on | Notes |
|---|---|---|
| Cable mark (port box + two coiled cables) | Header, footer, tab icon, Home hero, Homelab, About, Collections, login, dashboard | Main brand. On Home and the dashboard the cables carry a moving light. |
| Pixel handheld | ROMs page, "Retro games" cards | The ROMs page also uses the pixel font. |
| Slash circle with katakana | Movies and anime page, "Movies and anime" cards | Its banner has blade stripes and big faint katakana behind. |

All three are drawn as SVG in `gen/logos.py` (no image files), so they stay sharp
at any size.

## Colour

| Token | Dark (default) | Light | Used for |
|---|---|---|---|
| `--bg` | #0d0a22 | #f7f5ff | Page background |
| `--surface` / `--surface-2` | #16113a / #1f1849 | #ffffff / #f0ecfd | Cards, inputs, hover rows |
| `--border` / `--border-strong` | #2a2259 / #3d337c | #e3ddf7 / #cbc1ef | Dividers, inputs |
| `--text` / `--text-2` / `--text-3` | #f4f1ff / #c0b8e8 / #958dc4 | #170f3b / #463e70 / #62598d | Headings, body, labels |
| `--primary` | #19dcf5 cyan | #0a7d95 | Buttons, links, current page, focus |
| `--magenta` | #d23cf0 | #9d1bbd | Second cable colour, chart highlights |
| `--pink` | #ff3d9a | #c4146b | Movies and ROMs accents, selected tabs |
| `--mint` | #8ef0b4 | #1f9d5c | Port lights |
| `--ok` / `--warn` / `--bad` | green / amber / red | darker versions | Only for status |
| `--night` | #120d2e | same | Night panels in both themes |

Dark is the default. The sun/moon button switches to light and remembers it
(`localStorage.theme = "light"`). Body text keeps at least 4.5:1 contrast.

## Typography

- **Montserrat** 800 for headings and the OPAWIKS wordmark (matches the logo).
- **Manrope** for everything else, 16px body, line height 1.6.
- **Pixelify Sans** only on the ROMs page (headings, chips, buttons).
- Geist Mono for commands, addresses and file sizes.
- The small letter-spaced cyan "HOMELAB" appears only in the logo and the Home hero.

## Shapes and motifs

- **Ports**: small square RJ45 outlines (`.port`, coloured with `is-magenta`,
  `is-mint`, `is-pink`) mark numbers, setup facts and each service.
- **Night panels** (`.night`): 26px radius, faint grid, soft magenta and cyan glow.
- **Movies**: posters have one corner cut off, like the blade; pink neon edge on hover.
- **ROMs**: square pixel buttons with stepped corners, cartridge-style lists with a
  thick cyan top edge, scanlines in the banner.
- Radius: 6px small, 10px buttons and inputs, 16px cards, 20px room cards.
- Glow (`--glow`) only on hover of filled buttons and room cards.

## Components

- **Header**: cable mark + OPAWIKS / HOMELAB, links, theme switch, one cyan button
  last. The current page gets a short cyan underline ending in a magenta "plug".
- **Rooms** (`.room`): night cards for Homelab, Movies and anime, Retro games and
  Photos, each with its logo, one sentence, and whether this account can open it.
- **Patch list** (`.patch`): the services on the Homelab page, one port per row.
- **Switch** (`.switch`): a 1U switch drawing in the Homelab banner, one port per service.
- **Dashboard**: sidebar app; greeting in a night panel with the animated logo;
  numbers each with a coloured port; gauge in cyan to magenta.
- **Footer**: small cable mark, copyright, GitHub / LinkedIn / CV.

## Motion

Only the light running along the cables and the blinking port lights move, and
both stop when the visitor asks for reduced motion.
