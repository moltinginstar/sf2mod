"""Generate the sf2mod class icon set: one simple filled SVG per item class.

Weapons are drawn upright (tip at top) in a 64x64 frame and rotated 45deg so
every long weapon sits on the same diagonal, handle bottom-left.
Everything uses fill="currentColor" so the UI controls the colour.
"""

from __future__ import annotations

import math
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "icons"


def poly(pts) -> str:
  return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + " Z"


def circle(cx, cy, r) -> str:
  # Circle as a path so it can join an evenodd compound path.
  return f"M{cx - r:.1f},{cy:.1f} a{r},{r} 0 1 0 {2 * r},0 a{r},{r} 0 1 0 {-2 * r},0 Z"


def rect(x, y, w, h) -> str:
  return f"M{x},{y} h{w} v{h} h{-w} Z"


def diag(body: str) -> str:
  # Rotate onto the diagonal and scale up slightly so long weapons carry the
  # same visual weight as the compact icons.
  return f'<g transform="translate(32 32) scale(1.12) rotate(45) translate(-32 -32)">{body}</g>'


def p(d: str, evenodd: bool = False) -> str:
  rule = ' fill-rule="evenodd"' if evenodd else ""
  return f'<path d="{d}"{rule}/>'


def star(cx, cy, n, r_out, r_in, rot=-90.0):
  pts = []
  for i in range(2 * n):
    r = r_out if i % 2 == 0 else r_in
    a = math.radians(rot + i * 180 / n)
    pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
  return pts


ICONS: dict[str, str] = {}

# ── Weapons ────────────────────────────────────────────────────────────────
ICONS["sword"] = diag(
  p(poly([(28, 6), (32, -6), (36, 6), (36, 44), (28, 44)]))
  + p("M20,43 h24 a2.5,2.5 0 0 1 0,5 h-24 a2.5,2.5 0 0 1 0,-5 Z")
  + p(rect(29.5, 48, 5, 14))
  + p(circle(32, 64.5, 4))
)
ICONS["katana"] = diag(
  p("M28.5,45 C28.5,28 30.5,8 39,-6 C37.5,12 36,30 35.5,45 Z")
  + p("M23,45.5 h18 a2,2 0 0 1 0,4 h-18 a2,2 0 0 1 0,-4 Z")
  + p(rect(29.5, 49.5, 5.5, 18))
)
ICONS["dagger"] = diag(
  p(poly([(27.5, 22), (32, 6), (36.5, 22), (35.5, 40), (28.5, 40)]))
  + p("M21,39 h22 a2.5,2.5 0 0 1 0,5 h-22 a2.5,2.5 0 0 1 0,-5 Z")
  + p(rect(29.5, 44, 5, 12))
  + p(circle(32, 59, 4))
)
ICONS["spear"] = diag(
  p(poly([(32, -8), (38.5, 8), (32, 17), (25.5, 8)])) + p(rect(28, 17, 8, 3.5)) + p(rect(30, 20.5, 4, 49))
)
ICONS["staff"] = diag(p("M29,-4 h6 v72 h-6 Z") + p(rect(27, 5, 10, 4.5)) + p(rect(27, 54, 10, 4.5)))
ICONS["hammer"] = diag(
  p(rect(30, 24, 4, 44))
  + p("M20,8 h24 a2,2 0 0 1 2,2 v14 a2,2 0 0 1 -2,2 h-24 a2,2 0 0 1 -2,-2 v-14 a2,2 0 0 1 2,-2 Z")
)
ICONS["axe"] = diag(
  # Bearded axe: short neck, blade flaring up and down to a convex edge,
  # small poll on the back of the head.
  p("M30,14 h4 v56 a2,2 0 0 1 -4,0 Z")
  + p("M34,19 h4 C41,17 43,14 45,11 C50,19 50,35 45,43 C43,39 41,36 38,34 h-4 Z")
  + p("M30,21 h-4 v9 h4 Z")
)
ICONS["scythe"] = diag(
  # Snath with a hand grip, long crescent blade sweeping back from the top.
  p("M30,14 h4 v54 h-4 Z") + p("M34,14 C20,8 6,14 0,34 C8,24 20,20 34,23 Z") + p("M34,44 h7 a1.5,1.5 0 0 1 0,3 h-7 Z")
)
ICONS["chain"] = (
  p("M10,27 a5.5,5.5 0 0 1 10.5,-2 l7,30 a5.5,5.5 0 0 1 -10.5,2.5 Z")
  + p("M43.5,25 a5.5,5.5 0 0 1 10.5,2 l-7,30.5 a5.5,5.5 0 0 1 -10.5,-2.5 Z")
  + "".join(
    f'<ellipse cx="{x}" cy="{y}" rx="3.4" ry="2.4" transform="rotate({r} {x} {y})" fill="none" stroke="currentColor" stroke-width="2.2"/>'
    for x, y, r in ((19, 16, -50), (25.5, 11, -15), (32, 9.5, 0), (38.5, 11, 15), (45, 16, 50))
  )
)
ICONS["claws"] = "".join(
  p(f"M{x},40 C{x - 2},26 {x},14 {x + 7},4 C{x + 4},16 {x + 4},28 {x + 6},40 Z") for x in (15, 27, 39)
) + p("M12,40 h40 a4,4 0 0 1 4,4 v8 a4,4 0 0 1 -4,4 h-40 a4,4 0 0 1 -4,-4 v-8 a4,4 0 0 1 4,-4 Z")


def fan() -> str:
  cx, cy, r, r_in = 32, 54, 46, 8
  parts = []
  start, span, n, gap = -160, 140, 7, 2.2
  w = (span - gap * (n - 1)) / n
  for i in range(n):
    a0 = math.radians(start + i * (w + gap))
    a1 = a0 + math.radians(w)
    pts = [
      (cx + r_in * math.cos(a0), cy + r_in * math.sin(a0)),
      (cx + r * math.cos(a0), cy + r * math.sin(a0)),
      (cx + r * math.cos(a1), cy + r * math.sin(a1)),
      (cx + r_in * math.cos(a1), cy + r_in * math.sin(a1)),
    ]
    parts.append(p(poly(pts)))
  parts.append(p(circle(cx, cy, 5)))
  return "".join(parts)


ICONS["fan"] = fan()
ICONS["gun"] = diag(
  p(rect(30.5, -6, 3, 40))
  + p(rect(28, 30, 8, 16))
  + p(poly([(28, 46), (36, 46), (39, 68), (25, 68)]))
  + '<path d="M36,40 a5,5 0 0 1 0,10" fill="none" stroke="currentColor" stroke-width="2.5"/>'
)

# ── Ranged ─────────────────────────────────────────────────────────────────
ICONS["shuriken"] = p(poly(star(32, 32, 4, 29, 8, rot=-45)) + " " + circle(32, 32, 3.5), evenodd=True)
ICONS["kunai"] = diag(
  p(poly([(32, -2), (37.5, 20), (34, 26), (30, 26), (26.5, 20)]))
  + p(rect(30, 26, 4, 26))
  + p(circle(32, 59, 7) + " " + circle(32, 59, 3.8), evenodd=True)
)


def chakram() -> str:
  pts = star(32, 32, 8, 30, 24, rot=-90)
  return p(poly(pts) + " " + circle(32, 32, 16), evenodd=True)


ICONS["chakram"] = chakram()
ICONS["bomb"] = (
  p(circle(28, 40, 20))
  + p("M33,14 l8,-2 l3,8 l-8,3 Z")
  + '<path d="M42,13 C46,6 52,6 54,10" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"/>'
  + p(poly(star(56, 8, 4, 6, 2)))
)
ICONS["blaster"] = (
  p("M6,18 h40 l6,4 v8 h-46 a2,2 0 0 1 -2,-2 v-8 a2,2 0 0 1 2,-2 Z")
  + p("M18,30 h16 l-2,6 h-4 l4,22 h-12 Z")
  + p(rect(52, 22, 8, 4))
)

# ── Magic (by element) ─────────────────────────────────────────────────────
ICONS["fire"] = p(
  "M32,2 C40,16 52,24 52,40 C52,53 43,62 32,62 C21,62 12,53 12,40 C12,30 18,22 23,15 C25,25 29,28 31,30 C35,22 34,12 32,2 Z "
  "M32,58 C26,58 22,53 22,47 C22,41 27,37 30,31 C35,39 42,42 42,48 C42,54 38,58 32,58 Z",
  evenodd=True,
)
_flake = "".join(
  f'<g transform="rotate({a} 32 32)"><path d="M32,4 V60 M24,10 L32,17 L40,10 M24,54 L32,47 L40,54" '
  f'fill="none" stroke="currentColor" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/></g>'
  for a in (0, 60, 120)
)
ICONS["ice"] = _flake
ICONS["water"] = p(
  "M32,2 C32,2 10,28 10,42 A22,22 0 0 0 54,42 C54,28 32,2 32,2 Z M20,42 a12,12 0 0 0 8,11 a16,16 0 0 1 -4,-13 Z",
  evenodd=True,
)
ICONS["lightning"] = p(poly([(38, 2), (12, 36), (29, 36), (22, 62), (52, 24), (35, 24), (44, 2)]))
ICONS["wind"] = (
  '<path d="M6,22 H38 a8,8 0 1 0 -8,-8 M6,34 H50 a8,8 0 1 1 -8,8 M6,46 H26" '
  'fill="none" stroke="currentColor" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>'
)
ICONS["nature"] = (
  p("M10,54 C10,26 28,8 58,6 C58,36 40,54 10,54 Z M16,50 C26,40 36,30 48,16 C38,32 28,42 16,50 Z", evenodd=True)
  + '<path d="M10,54 L4,60" stroke="currentColor" stroke-width="4" stroke-linecap="round"/>'
)


def crescent(cx, cy, R, ox, oy, r) -> str:
  # Outer circle minus an offset circle, as a single closed outline.
  d = math.hypot(ox - cx, oy - cy)
  a = (R * R - r * r + d * d) / (2 * d)
  h = math.sqrt(R * R - a * a)
  ux, uy = (ox - cx) / d, (oy - cy) / d
  mx, my = cx + a * ux, cy + a * uy
  p1 = (mx - h * uy, my + h * ux)
  p2 = (mx + h * uy, my - h * ux)
  return f"M{p1[0]:.2f},{p1[1]:.2f} A{R},{R} 0 1 1 {p2[0]:.2f},{p2[1]:.2f} A{r},{r} 0 0 0 {p1[0]:.2f},{p1[1]:.2f} Z"


ICONS["dark"] = p(crescent(30, 34, 27, 44, 22, 22))
ICONS["earth"] = p(
  poly([(2, 58), (20, 22), (28, 32), (40, 10), (62, 58)]) + " " + poly([(36, 20), (40, 14), (46, 26), (41, 24)]),
  evenodd=True,
)
ICONS["arcane"] = p(poly(star(28, 34, 4, 26, 6))) + p(poly(star(50, 12, 4, 10, 2.5)))

# ── Armor / Helm ───────────────────────────────────────────────────────────
ICONS["armor"] = (
  # Cuirass with lamellar bands, plus separate shoulder plates.
  p(
    "M21,10 h7 c1,4 7,4 8,0 h7 l3,12 l-2,36 h-24 l-2,-36 Z "
    + rect(18, 30, 28, 2.5)
    + " "
    + rect(18, 39, 28, 2.5)
    + " "
    + rect(18, 48, 28, 2.5),
    evenodd=True,
  )
  + p("M6,16 C8,10 14,8 19,10 l-1,16 l-12,-2 Z")
  + p("M58,16 C56,10 50,8 45,10 l1,16 l12,-2 Z")
)
ICONS["helm"] = (
  # Kabuto: dome, brow band, flared neck guard, horned crest.
  p("M18,34 C18,20 24,13 32,13 C40,13 46,20 46,34 Z")
  + p(rect(14, 33, 36, 5))
  + p("M12,40 h40 l8,16 h-56 Z " + rect(8, 47, 48, 2.5), evenodd=True)
  + p("M30,20 C24,10 16,5 8,3 C13,9 20,16 27,23 Z")
  + p("M34,20 C40,10 48,5 56,3 C51,9 44,16 37,23 Z")
)


def main() -> None:
  OUT.mkdir(parents=True, exist_ok=True)
  for old in OUT.glob("*.svg"):
    old.unlink()
  for name, body in ICONS.items():
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="currentColor">{body}</svg>\n'
    (OUT / f"{name}.svg").write_text(svg)
  print(f"{len(ICONS)} icons -> {OUT}")


if __name__ == "__main__":
  main()
