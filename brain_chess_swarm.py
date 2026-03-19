import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

import brain_util as bu


@dataclass(frozen=True, slots=True)
class SwarmConfig:
    region: str = "NONE"
    scale: float = 1.0
    grid_size: int = 8
    grid_color: str = "rgba(0,255,200,0.95)"
    grid_stroke_width: int = 4
    arrow_color: str = "rgba(255,60,60,0.9)"
    arrow_stroke_width: int = 3
    proposal_color: str = "rgba(255,200,0,0.85)"
    max_rounds: int = 3
    vision_max_tokens: int = 400
    post_action_delay: float = 5.0


VISION_A_SYS = (
    "You analyze chess board screenshots playing as White (bottom)."
    " Identify all pieces, threats, and suggest one best move."
    " Reply with your move as FROM TO (e.g. e2 e4) and one line of reasoning."
)

VISION_B_SYS = (
    "You are a chess tactician analyzing the board image for White (bottom)."
    " Find the strongest tactical or positional move."
    " Reply with your move as FROM TO (e.g. e2 e4) and one line of reasoning."
)

MOVE_RE = re.compile(r"\b([a-h][1-8])\s*([a-h][1-8])\b")
THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def _parse_move(text: str) -> tuple[str, str] | None:
    cleaned = THINK_RE.sub("", text)
    m = MOVE_RE.search(cleaned)
    if not m:
        return None
    f, t = m.group(1), m.group(2)
    if f == t:
        return None
    return (f, t)


def _fire_vision_pair(image_b64: str, user_msg: str, cfg: SwarmConfig) -> dict[str, str]:
    specs = [("vision_a", VISION_A_SYS), ("vision_b", VISION_B_SYS)]
    results: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            pool.submit(
                bu.vlm_text, name,
                bu.make_vlm_request(sys, user_msg, image_b64=image_b64, max_tokens=cfg.vision_max_tokens),
            ): name
            for name, sys in specs
        }
        for f in as_completed(futures):
            results[futures[f]] = f.result() or ""
    return results


def _build_overlays(cfg: SwarmConfig, context: dict[str, Any], proposals: dict[str, tuple[str, str] | None] | None = None) -> list[dict[str, Any]]:
    overlays = _make_grid_overlays(cfg.grid_size, cfg.grid_color, cfg.grid_stroke_width)
    last_move = context.get("last_move", "")
    if len(last_move) >= 4:
        overlays.extend(_make_arrow_overlay(last_move[:2], last_move[2:4], cfg.arrow_color, cfg.grid_size, cfg.arrow_stroke_width, "LAST MOVE"))
    if proposals:
        for name, move in proposals.items():
            if move:
                overlays.extend(_make_arrow_overlay(move[0], move[1], cfg.proposal_color, cfg.grid_size, 2, f"{name}: {move[0]}{move[1]}"))
    return overlays


def run_step(cfg: SwarmConfig, context: dict[str, Any]) -> None:
    base_b64 = bu.capture("swarm", cfg.region, scale=cfg.scale)
    if not base_b64:
        return

    proposals: dict[str, tuple[str, str] | None] = {}

    for round_num in range(cfg.max_rounds):
        overlays = _build_overlays(cfg, context, proposals if round_num > 0 else None)
        annotated_b64 = bu.annotate("swarm", base_b64, overlays)
        if not annotated_b64:
            return

        user_msg = "White to move. Red arrow shows last move. What is the best move for White?"
        if round_num > 0 and proposals:
            user_msg = "White to move. Yellow arrows show previous proposals. Confirm or suggest better. FROM TO?"

        vision_replies = _fire_vision_pair(annotated_b64, user_msg, cfg)
        parsed: dict[str, tuple[str, str] | None] = {}
        for name, reply in vision_replies.items():
            parsed[name] = _parse_move(reply) if reply else None
        proposals.update(parsed)

        move_a = parsed.get("vision_a")
        move_b = parsed.get("vision_b")

        bu.route("swarm", ["log"],
                 log_event="broadcast",
                 log_label=f"round {round_num + 1}",
                 log_fields={
                     "round": round_num + 1,
                     "vision_a": vision_replies.get("vision_a", "")[:200],
                     "vision_b": vision_replies.get("vision_b", "")[:200],
                     "parsed_a": f"{move_a[0]} {move_a[1]}" if move_a else "",
                     "parsed_b": f"{move_b[0]} {move_b[1]}" if move_b else "",
                     "consensus": move_a == move_b if move_a and move_b else False,
                 })

        if move_a and move_b and move_a == move_b:
            _execute_move(cfg, move_a, context)
            return

    best = next((m for m in [proposals.get("vision_a"), proposals.get("vision_b")] if m), None)
    if best:
        _execute_move(cfg, best, context)


def _execute_move(cfg: SwarmConfig, move: tuple[str, str], context: dict[str, Any]) -> None:
    from_x, from_y = _uci_to_norm(move[0], cfg.grid_size)
    to_x, to_y = _uci_to_norm(move[1], cfg.grid_size)
    bu.device("swarm", cfg.region, [
        {"type": "drag", "x1": from_x, "y1": from_y, "x2": to_x, "y2": to_y}
    ])
    move_str = f"{move[0]}{move[1]}"
    context["last_move"] = move_str
    context.setdefault("history", []).append(move_str)


def main() -> None:
    args = bu.parse_brain_args(sys.argv[1:])
    cfg = SwarmConfig(region=args.region, scale=args.scale)
    context: dict[str, Any] = {}
    while True:
        run_step(cfg, context)
        time.sleep(cfg.post_action_delay)


def _uci_to_norm(square: str, grid_size: int = 8) -> tuple[int, int]:
    col = ord(square[0]) - ord('a')
    row = int(square[1]) - 1
    step = bu.SHARED.norm // grid_size
    return col * step + step // 2, bu.SHARED.norm - (row * step + step // 2)


def _make_grid_overlays(grid_size: int, color: str, stroke_width: int) -> list[dict[str, Any]]:
    overlays: list[dict[str, Any]] = []
    step = bu.SHARED.norm // grid_size
    for i in range(grid_size + 1):
        pos = i * step
        overlays.append(bu.overlay(points=[[pos, 0], [pos, bu.SHARED.norm]], stroke=color, stroke_width=stroke_width))
        overlays.append(bu.overlay(points=[[0, pos], [bu.SHARED.norm, pos]], stroke=color, stroke_width=stroke_width))
    return overlays


def _make_arrow_overlay(from_sq: str, to_sq: str, color: str, grid_size: int, stroke_width: int = 3, label: str = "") -> list[dict[str, Any]]:
    if not from_sq or not to_sq:
        return []
    step = bu.SHARED.norm // grid_size
    fx, fy = _uci_to_norm(from_sq, grid_size)
    tx, ty = _uci_to_norm(to_sq, grid_size)
    dx, dy = tx - fx, ty - fy
    length = math.hypot(dx, dy)
    if length == 0:
        return []
    ux, uy = dx / length, dy / length
    head_len = step * 0.55
    head_width = step * 0.32
    shaft_tip_x = tx - ux * head_len
    shaft_tip_y = ty - uy * head_len
    px, py = -uy, ux
    w1x = round(shaft_tip_x + px * head_width)
    w1y = round(shaft_tip_y + py * head_width)
    w2x = round(shaft_tip_x - px * head_width)
    w2y = round(shaft_tip_y - py * head_width)
    result = [
        bu.overlay(points=[[round(fx), round(fy)], [round(shaft_tip_x), round(shaft_tip_y)]], stroke=color, stroke_width=stroke_width),
        bu.overlay(points=[[round(tx), round(ty)], [w1x, w1y], [w2x, w2y]], closed=True, fill=color, stroke=color, stroke_width=1),
    ]
    if label:
        result.append(bu.overlay(points=[[round((fx + tx) // 2), round((fy + ty) // 2)]], stroke=color, stroke_width=1, label=label))
    return result


if __name__ == "__main__":
    main()
