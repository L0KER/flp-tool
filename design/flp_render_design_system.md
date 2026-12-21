---
name: "FLP Render — VERSE Inspired"
description: "Soft charcoal dark-mode design system with generous card radii, pill-shaped controls, and off-white primary actions inspired by modern studio tools."
---

## Overview

A soft, tactile dark-mode system inspired by the VERSE interface: velvety charcoal surfaces instead of harsh black, generous `18px` card corners, and `9999px` pill-shaped buttons, inputs, and segmented controls. The hierarchy relies on tonal surface steps and subtle hairline borders rather than heavy shadows or bright colors.

## Colors

Velvety charcoal canvas (`surface: #131313`), elevated graphite cards (`surface-container: #1E1E1E`), pill surfaces (`surface-container-high: #282828`), and a soft-white primary accent (`primary: #ECECEC` with `#131313` text) for the main action and active pills.

```yaml
colors:
  primary: "#ECECEC"
  on-primary: "#131313"
  secondary: "#D4D4D4"
  on-secondary: "#1C1C1C"
  surface: "#131313"
  surface-container-low: "#181818"
  surface-container: "#1E1E1E"
  surface-container-high: "#282828"
  on-surface: "#F2F2F2"
  on-surface-variant: "#949494"
  outline: "#343434"
  outline-variant: "#262626"
  error: "#FF5449"
  on-error: "#131313"
```

## Typography

Clean, neutral sans-serif (`Inter` for UI headings and body with native Cyrillic support) paired with `JetBrains Mono` for log timestamps, file paths, and bitrates.

```yaml
typography:
  headline-lg:
    fontFamily: "Inter"
    fontSize: 22px
    fontWeight: 600
    lineHeight: 28px
    letterSpacing: -0.4px
  headline-md:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: -0.1px
  title-sm:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: 0px
  body-md:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
  body-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 16px
    letterSpacing: 0px
  label-lg:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0px
  label-md:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0px
  label-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 14px
    letterSpacing: 0.2px
  mono-sm:
    fontFamily: "JetBrains Mono"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0px
```

## Layout & Spacing

Generous outer padding (`24px`) and card internal padding (`20px`), with `16px`–`20px` gaps between panels so each section breathes cleanly inside the 1280px desktop frame.

```yaml
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 20px
  2xl: 24px
```

## Elevation & Depth

Tonal surface layering (`#131313` -> `#1E1E1E` -> `#282828`) reinforced by soft `1px` borders (`#262626` / `#343434`). Zero drop shadows, zero blur.

## Shapes

Signature VERSE geometry: generous `18px` (`lg`) outer cards, `14px` (`md`) inner panels, and `9999px` (`full`) pills for all buttons, inputs, segmented controls, and toggles.

```yaml
rounded:
  sm: 8px
  DEFAULT: 12px
  md: 14px
  lg: 18px
  full: 9999px
```

## Motion & Micro-interaction

Smooth, understated transitions (`120ms` for hover/pill states, `180ms` for collapsible sections).

```yaml
motion:
  state-change:
    duration: 120ms
    delay: 0ms
    timingFunction: ease-out
  panel-toggle:
    duration: 180ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

Concise Russian studio terminology in sentence case, identical functional scope to FLP Render without decorative filler.

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Accordion** → `@components/accordion.html` — `accordion-single`, `accordion-group`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Toggle** → `@components/toggle.html` — `toggle-standard`, `toggle-label`, `toggle-description`
- **Typography** → `@components/typography.html` — `typography-display`, `typography-body`, `typography-label`
