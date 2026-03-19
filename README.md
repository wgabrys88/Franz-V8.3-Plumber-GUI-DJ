# franz-ai-plumber

A visual multi-agent system that controls a computer by looking at screenshots and acting through mouse/keyboard. A local VLM (Qwen3-VL) is the only intelligence. Everything else is dumb plumbing: routing, logging, capturing, clicking. No memory, no planning, no chain-of-thought orchestration. Each agent sees a fresh screenshot every cycle and proposes a move. The human wires agents together in the dashboard and watches data flow through glowing connections.

## What Makes This Weird

- **No memory.** Agents don't remember previous turns. Every cycle is a fresh screenshot + fresh VLM call. The board IS the state.
- **No orchestrator.** There is no central brain deciding what to do. Each agent runs independently in its own thread. The user defines the topology by dragging wires between chips in the HTML panel.
- **Visual-only reasoning.** The VLM receives a screenshot and a text prompt. It outputs 2 sentences naming chess squares. A regex extracts the move. That's it.
- **Plumbing, not programming.** The architecture is inspired by hardware PCB debug boards: chips (agents) sit on a canvas, wires carry data between them, and you observe signal flow in real time. The goal is to make agent orchestration a drag-and-drop wiring activity, not a coding activity.
- **Fully replayable.** Every event is logged to `log.jsonl`. The dashboard can reconstruct any run offline with scrubber, play/pause, and speed controls.

## Architecture

```mermaid
graph TB
    subgraph "Brain Process"
        BM[brain_manual.py]
    end

    subgraph "Panel Server"
        P[panel.py — Router + Logger]
        L[(log.jsonl)]
    end

    subgraph "Win32 Subprocess"
        W[win32.py — Screenshot + Mouse + Keyboard]
    end

    subgraph "VLM Server"
        V[Qwen3-VL via LM Studio]
    end

    subgraph "Dashboard"
        H[panel.html/js/css — Chip Canvas + Wiring]
    end

    BM -- "POST /route" --> P
    P -- "capture / device" --> W
    P -- "vlm_forward" --> V
    P -- "append" --> L
    P -- "SSE event: update" --> BM
    P -- "SSE event: update" --> H
    H -- "GET /logs" --> P
    H -- "POST /route (agent_start/stop/wire)" --> P
```

### Component Roles

| Component | Role | Intelligence |
|---|---|---|
| `panel.py` | HTTP router, logger, file server. Routes to 4 targets: `win32_capture`, `vlm`, `win32_device`, `log`. Serves dashboard. Manages SSE. | Zero |
| `brain_manual.py` | Listens to SSE, reads log for `agent_start`/`agent_stop` events, spawns per-agent threads that loop: capture → VLM → parse → propose → optionally execute | Zero (delegates to VLM) |
| `brain_util.py` | Stable API: `capture()`, `vlm_text()`, `device()`, `route()`, `make_vlm_request()` | Zero |
| `win32.py` | Screenshot, mouse drag/click, keyboard. Subprocess, no network | Zero |
| `panel.html/js/css` | Chip canvas with wiring, trace log, replay, zoom/pan | Zero |
| **Qwen3-VL** | Looks at screenshot, names two chess squares | **All of it** |

### The Single Communication Channel

Every inter-component message flows through one endpoint:

```
POST /route  { agent, recipients, ...payload }
```

Panel inspects `recipients[0]` and dispatches:

```mermaid
graph LR
    A[Any caller] -->|POST /route| P[panel.py]
    P -->|win32_capture| W[Screenshot]
    P -->|vlm| V[VLM Call]
    P -->|win32_device| D[Mouse/Keyboard]
    P -->|log| L[Log + SSE Broadcast]
```

The brain never talks to win32 directly. The dashboard never talks to the brain directly. Panel is the only hub.

## Agent Lifecycle

```mermaid
sequenceDiagram
    participant UI as Dashboard
    participant P as Panel
    participant B as Brain
    participant W as Win32
    participant V as VLM

    UI->>P: POST /route {agent_start, precise}
    P->>P: log + SSE broadcast
    B->>P: GET /logs (sees agent_start)
    B->>B: spawn precise thread

    loop auto_continue
        B->>P: POST /route [win32_capture]
        P->>W: capture screenshot
        W-->>P: PNG bytes
        P-->>B: image_b64

        B->>P: POST /route [vlm]
        P->>V: forward VLM request
        V-->>P: "The knight on b1... It should go to c3."
        P-->>B: VLM response

        B->>B: regex parse → b1→c3
        B->>P: POST /route [log] agent_proposal
        P->>P: log + SSE broadcast
        UI->>P: GET /logs (sees proposal, updates chip)
    end

    UI->>P: POST /route {agent_stop, precise}
    B->>P: GET /logs (sees agent_stop)
    B->>B: set stop flag, thread exits
```

## Dashboard: Chip Canvas + Wiring

The dashboard is not a passive monitor. It is the control surface.

### Chips

Each agent appears as a chip on an infinite canvas:

```
┌─────────────────────────┐
│ VLM  precise     15:21  │
├─────────────────────────┤
│  IN  │  OUT             │
│ (screenshot) (annotated)│
├─────────────────────────┤
│ SYS: [editable textarea]│
│ USR: [editable textarea]│
│ REPLY: (VLM response)   │
├─────────────────────────┤
│ ☐ execute  ☐ auto cont. │
●←in                  out→●
└─────────────────────────┘
```

- **SYS textarea**: editable system prompt, pre-filled per agent persona
- **USR textarea**: editable user message (e.g. "best move for white")
- **REPLY pane**: shows VLM response text, updated live
- **execute checkbox**: if checked, the agent will physically drag the mouse to execute its proposed move
- **auto continue checkbox**: toggles the agent on/off. Checking it sends `agent_start`, unchecking sends `agent_stop`
- **Wire dots**: cyan dot (right) = output, orange dot (left) = input

### Wiring

Drag from a cyan output dot to an orange input dot to create a wire. Wires are bezier curves rendered in SVG.

```mermaid
graph LR
    P[precise ●] -->|wire| S[● spatial]
    P -->|wire| C[● creative]
```

When a wire fires:
1. Source agent emits `agent_proposal` with `fields.reply`
2. Dashboard finds all wires from that source
3. For each wired target: injects the reply text into the target's USR textarea
4. Wire SVG path glows cyan for 1.5 seconds
5. Logs `agent_wire` event through `/route`
6. If target has auto-continue checked: sends `agent_stop` then `agent_start` with the new user text, restarting the target agent with the source's output as input

This means you can chain agents: precise analyzes the board → its reply flows into spatial's user prompt → spatial re-analyzes with that context. The wiring is the orchestration. No code needed.

### Infinite Canvas

- **Scroll wheel**: zoom in/out (0.15x to 3x) toward cursor position
- **Drag empty space**: pan the canvas
- **Drag chip header**: reposition individual chips
- **Click wire**: delete it
- **Resize chip**: all chips sync size via ResizeObserver

### Trace Sidebar

Right panel shows every logged event with timestamp, event type, agent name, label, duration, token count. Click any row to highlight it and view associated images.

### Offline Replay

Load any `runs/` folder via the LOAD button. The dashboard reconstructs the entire run from `log.jsonl` with scrubber, play/pause, and speed controls (0.25x to 16x).

## Run Log Analysis

A real run from `runs/20260319_152103/log.jsonl` (the `precise` agent with auto-continue + execute, wired to `spatial`):

| Time | Event | Agent | What Happened |
|---|---|---|---|
| +0s | startup | — | Region selected, scale 0.884, server starts |
| +7s | agent_start | precise | User checked auto-continue, execute=false |
| +7s | capture_done | precise | Screenshot captured (0.2s) |
| +8s | vlm_forward | precise | Image + prompt sent to Qwen3-VL |
| +21s | vlm_response | precise | "knight on b1... go to c3" (13.7s, 28 tokens) |
| +21s | agent_proposal | precise | Parsed: b1→c3 |
| +22s | vlm_response | precise | "pawn on e2... go to e4" (10.1s, 30 tokens) |
| +39s | vlm_response | precise | "Queen on d1... go to e2" (7.4s, 17 tokens) |
| +62s | agent_start | precise | Restarted with execute=true |
| +77s | agent_proposal | precise | "knight on g1... move to e2", parsed g1→f2 |
| +77s | agent_executed | precise | **Physical drag: g1→f2** (0.5s) |
| +85s | agent_proposal | precise | "knight on g2... go to d3", parsed g2→d3 |
| +85s | agent_executed | precise | **Physical drag: g2→d3** (0.56s) |
| +94s | agent_proposal | precise | "pawn on h2... capture on g3", parsed h2→g3 |
| +94s | agent_executed | precise | **Physical drag: h2→g3** (0.55s) |
| +150s | agent_wire | precise | Wire fires: precise→spatial, text injected |
| +150s | agent_proposal | precise | "pawn on h2... advance to h4" |
| +167s | agent_wire | precise | Wire fires again with new proposal |
| +201s | agent_start | spatial | **Spatial agent activated via wire** with precise's reply as user text |
| +201s | vlm_forward | spatial | Spatial sees board + precise's analysis as context |
| +224s | agent_proposal | spatial | "pawn on h2 should go to h4" — agrees with precise |

Key observations:
- VLM response times: 7-26 seconds per call on local Qwen3-VL
- The agent loops continuously when auto-continue is checked (capture→VLM→propose→repeat)
- Wire forwarding works: precise's output becomes spatial's input
- Spatial received precise's analysis as its user prompt and produced a corroborating move
- Execute mode physically moves pieces on screen via win32 mouse drag
- One VLM call hit the 400 token limit (finish_reason: "length") and produced confused rambling — the 2-sentence constraint in the system prompt is critical

## File Structure

```
franz-ai-plumber/
├── panel.py              # HTTP server, router, logger (587 lines)
├── panel.html            # Dashboard HTML shell
├── panel.js              # Dashboard logic: chips, wiring, zoom, replay (805 lines)
├── panel.css             # Dark theme, chip layout, wire styles
├── brain_manual.py       # Chess multi-agent brain (SSE listener + agent threads)
├── brain_util.py         # Brain API (capture, vlm_text, device, route)
├── win32.py              # Windows automation subprocess
└── runs/
    └── YYYYMMDD_HHMMSS/
        ├── log.jsonl     # Complete event log
        └── images/       # All captured/VLM screenshots as PNG
```

## Running

Prerequisites: Python 3.13, Windows (for win32.py), LM Studio with Qwen3-VL loaded on port 1235.

```bash
python panel.py brain_manual.py
```

1. Select capture region (drag rectangle over chess board)
2. Select scale reference (drag horizontal line for coordinate calibration)
3. Dashboard opens in browser at http://127.0.0.1:1236
4. Type a user message in any chip's USR textarea (e.g. "best move for white")
5. Check "auto continue" to start the agent
6. Optionally check "execute" to let the agent physically move pieces
7. Drag wires between chips to chain agent outputs to inputs
8. Watch the trace sidebar for real-time event flow

## Adding a New Brain

1. Create `brain_newname.py`
2. Use `brain_util.py` API exclusively: `capture()`, `vlm_text()`, `device()`, `route()`
3. Panel.py: zero changes. Win32: zero changes. Dashboard: zero changes.

## Future: Visual Plumbing

The wiring system is the seed of something bigger. Right now it connects chess agents. But the architecture is general:

- Any chip that emits a proposal can wire to any chip that accepts input
- The wire carries text (the VLM reply) from output to input
- The target agent restarts with the new input automatically
- All wire events are logged and replayable

The next step is making the plumbing itself visual and general-purpose:
- Drag-and-drop chip creation (not just pre-defined agents)
- Wire type selection (text, image, coordinates)
- Conditional wiring (fire only if reply contains certain patterns)
- Fan-out/fan-in topologies (one source → multiple targets, multiple sources → one aggregator)
- Save/load wire configurations as "circuits"

The goal: you never write orchestration code. You wire chips on a canvas and watch data flow. The VLM is the only intelligence. Everything else is plumbing you can see.

## Prompt for Future AI Chat Sessions

Use this prompt when starting a new conversation about this project with Claude or similar:

---

**Project: franz-ai-plumber — Visual multi-agent VLM plumbing system**

You are working on franz-ai-plumber, a system where local VLM (Qwen3-VL via LM Studio on port 1235) is the ONLY intelligence. Everything else is dumb plumbing.

**Architecture:**
- `panel.py`: HTTP server on port 1236. Single endpoint `POST /route` dispatches to 4 targets: `win32_capture`, `vlm`, `win32_device`, `log`. Serves dashboard. SSE broadcasts `event: update` on every log write. Appends all events to `runs/<timestamp>/log.jsonl`.
- `brain_manual.py`: Connects to panel's `/events` SSE stream. On `event: update`, fetches `/logs?after=N` to read new entries. On `agent_start` entry: spawns a thread that loops capture→VLM→regex parse→propose→optionally execute. On `agent_stop`: sets stop flag. Reads `agent` from entry top-level (not from `fields`).
- `brain_util.py`: Stable API surface. `capture()`, `vlm_text()`, `device()`, `route()`, `make_vlm_request()`. All calls go through `POST /route`.
- `win32.py`: Subprocess for screenshot/mouse/keyboard. No network.
- `panel.html/js/css`: Dashboard with chip canvas. 3 pre-created agent chips (precise, creative, spatial) with editable SYS/USR textareas, checkboxes for execute and auto-continue. Wire dots on chips for drag-to-connect wiring. Infinite canvas with zoom/pan. SVG bezier wires that glow cyan when data transfers. Trace sidebar. Full offline replay from log.jsonl.

**Key invariants:**
- Python 3.13 stdlib ONLY. Zero pip dependencies. No comments in code. No dead code.
- All inter-component communication through `POST /route`. Brain never talks to win32 directly.
- VLM calls are the expensive operation (7-25 seconds each). Max 1-2 per agent per step.
- All text parsing is deterministic regex, never VLM. `re.compile()` at module level.
- `_log()` in panel.py has named kwargs: `event, from_comp, to_comp, agent, request_id, label, error, finish_reason, duration, tokens, image, **extra`. The `**extra` goes into `fields` dict. When brain reads log entries, `agent` is at entry top-level, other data is in `fields`.
- `_handle_log()` spreads `log_fields` as `**kwargs` to `_log()`, so `log_fields` must NOT contain keys that collide with `_log()`'s named params (agent, error, label, etc.).
- Wire events: dashboard sends `agent_wire` log events. When wire fires, it injects source reply into target's USR textarea, then if target has auto-continue checked, sends stop+start to restart target with new input.
- Dashboard works both live (SSE) and offline (load folder, replay from log.jsonl).

**What's special:**
- No memory — agents see fresh screenshots each cycle, the board IS the state
- No orchestrator — user defines topology by wiring chips in the dashboard
- Fully replayable — every event in log.jsonl, dashboard reconstructs any run
- The wiring system is the embryo of visual plumbing where orchestration is drag-and-drop, not code

**Standards:** Extreme minimalism. Every line earns its place. Modern Python (match/case, PEP 695 types, frozen dataclasses). Vanilla JS, no frameworks, latest Chrome only. ASCII only everywhere.

---
