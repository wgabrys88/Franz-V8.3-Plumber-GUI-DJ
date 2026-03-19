import math
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

import brain_util as bu


@dataclass(frozen=True, slots=True)
class DebateConfig:
    region: str = "NONE"
    scale: float = 1.0
    grid_size: int = 8
    grid_color: str = "rgba(0,255,200,0.95)"
    grid_stroke_width: int = 4
    arrow_color: str = "rgba(255,60,60,0.9)"
    arrow_stroke_width: int = 3
    proposal_a_color: str = "rgba(0,200,255,0.85)"
    proposal_b_color: str = "rgba(255,200,0,0.85)"
    vision_max_tokens: int = 400
    debate_max_tokens: int = 300
    max_rounds: int = 3
    post_action_delay: float = 5.0


EYE_A_SYS = (
    "You are Eye-A, a chess board observer playing as White (bottom)."
    " Describe what you see: piece positions, threats, opportunities."
    " Propose one move as FROM TO (e.g. e2 e4) with a short reason why."
)

EYE_B_SYS = (
    "You are Eye-B, a chess board observer playing as White (bottom)."
    " Focus on tactics: pins, forks, skewers, hanging pieces."
    " Propose one move as FROM TO (e.g. e2 e4) with a short reason why."
)

DEBATER_A_SYS = (
    "You are Debater-A, a chess strategist for White."
    " You receive move proposals from two visual observers who can see the board."
    " You cannot see the board. Evaluate the proposals based on chess principles."
    " Pick the best move or suggest a better one."
    " Reply with your chosen move as FROM TO (e.g. e2 e4) and your reasoning."
)

DEBATER_B_SYS = (
    "You are Debater-B, a chess tactician for White."
    " You receive move proposals from two visual observers and Debater-A's opinion."
    " You cannot see the board. Challenge weak reasoning, support strong moves."
    " Reply with your final move as FROM TO (e.g. e2 e4) and why."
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


def _fire_eyes(image_b64: str, user_msg: str, cfg: DebateConfig) -> dict[str, str]:
    specs = [("eye_a", EYE_A_SYS), ("eye_b", EYE_B_SYS)]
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


def _fire_debate(eye_a_text: str, eye_b_text: str, history: list[str], cfg: DebateConfig) -> dict[str, str]:
    recent = ", ".join(history[-5:]) if history else "none"
    debate_input_a = (
        f"Eye-A proposes: {eye_a_text[:300]}\n"
        f"Eye-B proposes: {eye_b_text[:300]}\n"
        f"Recent moves: {recent}\n"
        f"Which move is best for White? Pick one or suggest better."
    )
    debater_a_reply = bu.vlm_text(
        "debater_a",
        bu.make_vlm_request(DEBATER_A_SYS, debate_input_a, max_tokens=cfg.debate_max_tokens),
    ) or ""

    debate_input_b = (
        f"Eye-A proposes: {eye_a_text[:300]}\n"
        f"Eye-B proposes: {eye_b_text[:300]}\n"
        f"Debater-A says: {debater_a_reply[:300]}\n"
        f"Recent moves: {recent}\n"
        f"What is the final best move for White?"
    )
    debater_b_reply = bu.vlm_text(
        "debater_b",
        bu.make_vlm_request(DEBATER_B_SYS, debate_input_b, max_tokens=cfg.debate_max_tokens),
    ) or ""

    return {"debater_a": debater_a_reply, "debater_b": debater_b_reply}


def run_step(cfg: DebateConfig, context: dict[str, Any]) -> None:
    base_b64 = bu.capture("debate", cfg.region, scale=cfg.scale)
    if not base_b64:
        return

    last_move = context.get("last_move", "")
    history = context.get("history", [])

    overlays = _make_grid_overlays(cfg.grid_size, cfg.grid_color, cfg.grid_stroke_width)
    if len(last_move) >= 4:
        overlays.extend(_make_arrow_overlay(last_move[:2], last_move[2:4], cfg.arrow_color, cfg.grid_size, cfg.arrow_stroke_width, "LAST"))

    annotated_b64 = bu.annotate("debate", base_b64, overlays)
    if not annotated_b64:
        return

    eye_msg = "White to move. Red arrow shows last move. What do you see and what move do you propose?"

    eye_replies = _fire_eyes(annotated_b64, eye_msg, cfg)
    eye_a_text = eye_replies.get("eye_a", "")
    eye_b_text = eye_replies.get("eye_b", "")
    eye_a_move = _parse_move(eye_a_text)
    eye_b_move = _parse_move(eye_b_text)

    bu.route("debate", ["log"],
             log_event="broadcast", log_label="eyes",
             log_fields={
                 "eye_a": eye_a_text[:200],
                 "eye_b": eye_b_text[:200],
                 "eye_a_move": f"{eye_a_move[0]} {eye_a_move[1]}" if eye_a_move else "",
                 "eye_b_move": f"{eye_b_move[0]} {eye_b_move[1]}" if eye_b_move else "",
             })

    if eye_a_move and eye_b_move and eye_a_move == eye_b_move:
        bu.route("debate", ["log"],
                 log_event="broadcast", log_label="eyes_agree",
                 log_fields={"move": f"{eye_a_move[0]} {eye_a_move[1]}", "skipped_debate": True})
        _execute_move(cfg, eye_a_move, context)
        return

    debate_replies = _fire_debate(eye_a_text, eye_b_text, history, cfg)
    da_text = debate_replies.get("debater_a", "")
    db_text = debate_replies.get("debater_b", "")
    da_move = _parse_move(da_text)
    db_move = _parse_move(db_text)

    bu.route("debate", ["log"],
             log_event="broadcast", log_label="debate",
             log_fields={
                 "debater_a": da_text[:200],
                 "debater_b": db_text[:200],
                 "debater_a_move": f"{da_move[0]} {da_move[1]}" if da_move else "",
                 "debater_b_move": f"{db_move[0]} {db_move[1]}" if db_move else "",
                 "consensus": da_move == db_move if da_move and db_move else False,
             })

    final = next((m for m in [db_move, da_move, eye_a_move, eye_b_move] if m), None)
    if final:
        _execute_move(cfg, final, context)


def _execute_move(cfg: DebateConfig, move: tuple[str, str], context: dict[str, Any]) -> None:
    from_x, from_y = _uci_to_norm(move[0], cfg.grid_size)
    to_x, to_y = _uci_to_norm(move[1], cfg.grid_size)
    bu.device("debate", cfg.region, [
        {"type": "drag", "x1": from_x, "y1": from_y, "x2": to_x, "y2": to_y}
    ])
    move_str = f"{move[0]}{move[1]}"
    context["last_move"] = move_str
    context.setdefault("history", []).append(move_str)


def main() -> None:
    args = bu.parse_brain_args(sys.argv[1:])
    cfg = DebateConfig(region=args.region, scale=args.scale)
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
