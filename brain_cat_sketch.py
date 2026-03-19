import re
import sys
import time
from dataclasses import dataclass
from typing import Any

import brain_util as bu


@dataclass(frozen=True, slots=True)
class SketchConfig:
    region: str = "NONE"
    scale: float = 1.0
    max_strokes: int = 8
    vision_max_tokens: int = 400
    stroke_delay: float = 0.15
    post_step_delay: float = 2.0
    overlay_color: str = "rgba(0,200,255,0.7)"


ARTIST_SYS = (
    "You are a sketch artist drawing a cat on a white canvas using grey brush drag strokes."
    " Coordinates are 0-1000 normalized (0,0=top-left, 1000,1000=bottom-right)."
    " A cat needs: oval head (center ~400-600,250-400), two triangle ears above head,"
    " eyes, nose, whiskers, oval body below (400-600,450-700), four legs, tail."
    " Each stroke is a drag from one point to another."
    " Reply with 5-8 strokes, one per line: X1,Y1 TO X2,Y2"
)

GUARD_SYS = (
    "You are a sketch quality guard reviewing a cat drawing in progress."
    " Look at what exists and what is missing."
    " Add strokes that complete missing features: ears, eyes, whiskers, legs, tail, body outline."
    " Avoid areas that already have ink."
    " Coordinates are 0-1000 normalized (0,0=top-left, 1000,1000=bottom-right)."
    " Reply with 5-8 NEW strokes, one per line: X1,Y1 TO X2,Y2"
)

STROKE_RE = re.compile(r"(\d{1,4})\s*,\s*(\d{1,4})\s+(?:to\s+)?(\d{1,4})\s*,\s*(\d{1,4})", re.IGNORECASE)
THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
FROM_RE = re.compile(r"FROM_?", re.IGNORECASE)
TO_RE = re.compile(r"TO_(?=\d)", re.IGNORECASE)


def _parse_strokes(text: str) -> list[tuple[int, int, int, int]]:
    cleaned = THINK_RE.sub("", text)
    cleaned = FROM_RE.sub("", cleaned)
    cleaned = TO_RE.sub("", cleaned)
    out: list[tuple[int, int, int, int]] = []
    for m in STROKE_RE.finditer(cleaned):
        x1, y1, x2, y2 = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        if all(0 <= v <= 1000 for v in (x1, y1, x2, y2)):
            out.append((x1, y1, x2, y2))
    return out


REGIONS: dict[str, tuple[int, int, int, int]] = {
    "head": (300, 150, 700, 350),
    "ears": (300, 50, 700, 200),
    "body": (300, 350, 700, 700),
    "legs": (250, 600, 750, 950),
    "tail": (600, 400, 950, 700),
}


def _build_story(strokes: list[tuple[int, int, int, int]]) -> str:
    if not strokes:
        return "Empty canvas. Nothing drawn yet. All regions available: head, ears, body, legs, tail."
    counts: dict[str, int] = {r: 0 for r in REGIONS}
    for x1, y1, x2, y2 in strokes:
        mx, my = (x1 + x2) // 2, (y1 + y2) // 2
        for name, (rx1, ry1, rx2, ry2) in REGIONS.items():
            if rx1 <= mx <= rx2 and ry1 <= my <= ry2:
                counts[name] += 1
                break
    have = [f"{r}:{c}" for r, c in counts.items() if c > 0]
    miss = [r for r, c in counts.items() if c == 0]
    return f"{len(strokes)} strokes. Have: {', '.join(have) or 'none'}. Missing: {', '.join(miss) or 'none'}."


def _build_overlays(cfg: SketchConfig, strokes: list[tuple[int, int, int, int]], story: str) -> list[dict[str, Any]]:
    ovs: list[dict[str, Any]] = []
    for x1, y1, x2, y2 in strokes:
        ovs.append(bu.overlay(points=[[x1, y1], [x2, y2]], stroke=cfg.overlay_color, stroke_width=2))
    if story:
        ovs.append(bu.overlay(points=[[10, 10]], stroke="rgba(255,255,100,0.9)", stroke_width=1, label=story[:80]))
    return ovs


def _fire_vision(agent: str, sys_prompt: str, image_b64: str, story: str, cfg: SketchConfig) -> str:
    user_msg = f"SITUATION: {story}\n\nDraw a cat. Give 5-8 new drag strokes for missing parts."
    return bu.vlm_text(
        agent,
        bu.make_vlm_request(sys_prompt, user_msg, image_b64=image_b64, max_tokens=cfg.vision_max_tokens),
    ) or ""


def _execute_strokes(cfg: SketchConfig, strokes: list[tuple[int, int, int, int]], all_strokes: list[tuple[int, int, int, int]]) -> list[list[int]]:
    executed: list[list[int]] = []
    for x1, y1, x2, y2 in strokes[:cfg.max_strokes]:
        bu.device("sketch", cfg.region, [{"type": "drag", "x1": x1, "y1": y1, "x2": x2, "y2": y2}])
        all_strokes.append((x1, y1, x2, y2))
        executed.append([x1, y1, x2, y2])
        time.sleep(cfg.stroke_delay)
    return executed


def run_step(cfg: SketchConfig, ctx: dict[str, Any]) -> None:
    strokes = ctx.setdefault("strokes", [])
    step = ctx.get("step", 0)
    story = _build_story(strokes)

    base_b64 = bu.capture("sketch", cfg.region, scale=cfg.scale)
    if not base_b64:
        return

    ovs = _build_overlays(cfg, strokes, story)
    img = bu.annotate("sketch", base_b64, ovs) if ovs else base_b64

    artist_reply = _fire_vision("artist", ARTIST_SYS, img, story, cfg)
    artist_strokes = _parse_strokes(artist_reply)
    artist_executed = _execute_strokes(cfg, artist_strokes, strokes)

    story = _build_story(strokes)
    base_b64 = bu.capture("sketch", cfg.region, scale=cfg.scale)
    if not base_b64:
        return
    ovs = _build_overlays(cfg, strokes, story)
    img = bu.annotate("sketch", base_b64, ovs) if ovs else base_b64

    guard_reply = _fire_vision("guard", GUARD_SYS, img, story, cfg)
    guard_strokes = _parse_strokes(guard_reply)
    guard_executed = _execute_strokes(cfg, guard_strokes, strokes)

    ctx["step"] = step + 1
    bu.route("sketch", ["log"],
             log_event="broadcast",
             log_label=f"step {step + 1}",
             log_fields={
                 "story": _build_story(strokes),
                 "artist_strokes": len(artist_strokes),
                 "guard_strokes": len(guard_strokes),
                 "artist_coords": artist_executed,
                 "guard_coords": guard_executed,
             })


def main() -> None:
    args = bu.parse_brain_args(sys.argv[1:])
    cfg = SketchConfig(region=args.region, scale=args.scale)
    ctx: dict[str, Any] = {"strokes": [], "step": 0}
    while True:
        run_step(cfg, ctx)
        time.sleep(cfg.post_step_delay)


if __name__ == "__main__":
    main()
