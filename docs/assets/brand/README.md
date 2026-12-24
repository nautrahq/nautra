# Nautra brand assets

| File | Use |
|---|---|
| `nautra-symbol.png`, `nautra-symbol-dark.png` | The symbol alone, transparent, 1024×1024. For 40 px and up. |
| `nautra-symbol.svg`, `nautra-symbol-dark.svg` | The same as vectors, for showing it large. |
| `nautra-symbol-small.png` | The simplified symbol, for anything shown under 40 px, such as a favicon. |
| `nautra-logo-horizontal.png`, `nautra-logo-horizontal-dark.png` | Symbol and wordmark, transparent. |
| `nautra-cover.png`, `nautra-cover-dark.png` | README header, 1440×606. |
| `nautra-ogp.png` | Social preview, 1200×630. |
| `nautra-avatar.png` | The picture of the GitHub organization, opaque, 512×512. |
| `source/nautra-brand.pdf` | The designer's file: every form of the logo as vectors, one to a page. |
| `source/og-image.png` | The designer's social preview. |

The `-dark` variants are for dark backgrounds: the three colours are a step
brighter and the wordmark is white.

Regenerate everything with `python3 docs/assets/brand/build.py` (needs Pillow and
pypdfium2). It only renders the designer's file; it does not redraw the logo.

## Using the logo

- Leave clear space of 0.4 × the symbol's height on every side.
- Show the horizontal logo at least 195 px wide.
- Do not tilt it, stretch it, add a shadow, recolour it, set the name in
  another typeface, or put it on a ground it does not stand out from.

## Colours

| | On light | On dark |
|---|---|---|
| Indigo | `#3C1AA6` | `#5A3CE0` |
| Violet (WebAssembly's purple) | `#654FF0` | `#7B68FF` |
| Lilac | `#C578FC` | `#C98CFF` |
| Wordmark | `#2B2B2B` | `#FFFFFF` |

## Terms

The Nautra name and logo are trademarks of Aid-On and are **not** covered by
the Apache License; see [TRADEMARKS.md](../../../TRADEMARKS.md).

The wordmark is drawn, not set in a typeface. The playground's social preview
uses [Outfit](https://github.com/Outfitio/Outfit-Fonts), bundled in `font/` under the SIL Open Font License 1.1 (`font/OFL.txt`).
