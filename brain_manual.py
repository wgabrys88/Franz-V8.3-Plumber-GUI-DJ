import json
import re
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from http.client import HTTPResponse
from typing import Any

import brain_util as bu


@dataclass(frozen=True, slots=True)
class ManualConfig:
    panel_url: str = f"http://127.0.0.1:{bu.SHARED.panel_port}"
    poll_interval: float = 0.5


SQUARE_RE = re.compile(r"[a-h][1-8]")
THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)

_SYS_PRECISE = """
You are a chess grandmaster analyzing a board position.
The user shows a chessboard screenshot and asks about it.
Answer in exactly 2 sentences.
Sentence 1: name the source square like e2 or d7.
Sentence 2: name the destination square.
Use standard notation: columns a-h left to right, rows 1-8 bottom to top.
Example: The rook on a1 is best. It should go to a5.
Analyze the position methodically.
"""

_SYS_CREATIVE = """
You are a chess grandmaster analyzing a board position.
The user shows a chessboard screenshot and asks about it.
Answer in exactly 2 sentences.
Sentence 1: name the source square like e2 or d7.
Sentence 2: name the destination square.
Use standard notation: columns a-h left to right, rows 1-8 bottom to top.
Example: The rook on a1 is best. It should go to a5.
Find surprising or aggressive moves.
"""

_SYS_SPATIAL = """
You are a chess grandmaster analyzing a board position.
The user shows a chessboard screenshot and asks about it.
Answer in exactly 2 sentences.
Sentence 1: name the source square like e2 or d7.
Sentence 2: name the destination square.
Use standard notation: columns a-h left to right, rows 1-8 bottom to top.
Example: The rook on a1 is best. It should go to a5.
Focus on piece coordination and board control.
"""

_PROMPTS: dict[str, str] = {
    "precise": _SYS_PRECISE,
    "creative": _SYS_CREATIVE,
    "spatial": _SYS_SPATIAL,
}


def _sq_to_xy(sq: str) -> tuple[int, int]:
    col = ord(sq[0]) - ord("a")
    row = int(sq[1]) - 1
    return col * 125 + 62, (7 - row) * 125 + 62


def _parse_drag(text: str) -> tuple[int, int, int, int] | None:
    cleaned = THINK_RE.sub("", text)
    squares = SQUARE_RE.findall(cleaned)
    if len(squares) < 2:
        return None
    if squares[0] == squares[1]:
        return None
    x1, y1 = _sq_to_xy(squares[0])
    x2, y2 = _sq_to_xy(squares[1])
    return (x1, y1, x2, y2)


def _sq_label(drag: tuple[int, int, int, int] | None, text: str) -> str:
    if not drag:
        return ""
    cleaned = THINK_RE.sub("", text)
    squares = SQUARE_RE.findall(cleaned)
    return f"{squares[0]}->{squares[1]}" if len(squares) >= 2 else ""


def _agent_loop(
    name: str, system: str, user: str, execute: bool,
    auto_continue: bool, region: str, scale: float,
    stop: threading.Event,
) -> None:
    while not stop.is_set():
        try:
            img = bu.capture(name, region, scale=scale)
            if not img:
                break
            reply = bu.vlm_text(name, bu.make_vlm_request(system, user, image_b64=img))
            if not reply:
                break
            drag = _parse_drag(reply)
            label = _sq_label(drag, reply)
            bu.route(name, ["log"],
                     log_event="agent_proposal",
                     log_fields={
                         "reply": reply[:300],
                         "drag": label,
                         "x1": drag[0] if drag else 0,
                         "y1": drag[1] if drag else 0,
                         "x2": drag[2] if drag else 0,
                         "y2": drag[3] if drag else 0,
                     })
            if execute and drag:
                bu.device(name, region, [{"type": "drag", "x1": drag[0], "y1": drag[1], "x2": drag[2], "y2": drag[3]}])
                bu.route(name, ["log"],
                         log_event="agent_executed",
                         log_fields={
                             "drag": label,
                             "x1": drag[0], "y1": drag[1],
                             "x2": drag[2], "y2": drag[3],
                         })
        except Exception:
            break
        if not auto_continue or stop.is_set():
            break


def _fetch_logs(cfg: ManualConfig, after: int) -> tuple[list[dict[str, Any]], int]:
    try:
        with urllib.request.urlopen(f"{cfg.panel_url}/logs?after={after}", timeout=5) as resp:
            data = json.loads(resp.read())
        entries = data.get("lines", [])
        total = data.get("total", after)
        return entries, total
    except Exception:
        return [], after


def _read_sse(resp: HTTPResponse, cfg: ManualConfig, region: str, scale: float) -> None:
    agents: dict[str, tuple[threading.Thread, threading.Event]] = {}
    log_seq = 0

    for raw_line in resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if line == "event: update":
            entries, log_seq = _fetch_logs(cfg, log_seq)
            for entry in entries:
                ev = entry.get("event", "")
                fields = entry.get("fields", {})
                match ev:
                    case "agent_start":
                        agent_name = entry.get("agent", "")
                        if not agent_name:
                            continue
                        if agent_name in agents:
                            old_thread, old_stop = agents[agent_name]
                            old_stop.set()
                            old_thread.join(timeout=2.0)
                        system = fields.get("system", _PROMPTS.get(agent_name, ""))
                        user = fields.get("user", "")
                        execute = fields.get("execute", False)
                        auto_continue = fields.get("auto_continue", False)
                        stop_ev = threading.Event()
                        t = threading.Thread(
                            target=_agent_loop,
                            args=(agent_name, system, user, execute, auto_continue, region, scale, stop_ev),
                            daemon=True,
                        )
                        agents[agent_name] = (t, stop_ev)
                        t.start()
                    case "agent_stop":
                        agent_name = entry.get("agent", "")
                        if agent_name in agents:
                            _, stop_ev = agents[agent_name]
                            stop_ev.set()
                            del agents[agent_name]


def main() -> None:
    args = bu.parse_brain_args(sys.argv[1:])
    cfg = ManualConfig()
    while True:
        try:
            req = urllib.request.Request(f"{cfg.panel_url}/events")
            resp = urllib.request.urlopen(req, timeout=None)
            _read_sse(resp, cfg, args.region, args.scale)
        except Exception:
            time.sleep(cfg.poll_interval)


if __name__ == "__main__":
    main()
