"""Render BENCHMARKS.md from the raw benchmark runs in benchmarks/.

    make bench-report                        # = .venv/bin/python scripts/bench_report.py
    .venv/bin/python scripts/bench_report.py --check   # exit 1 if BENCHMARKS.md is stale

Every number in BENCHMARKS.md comes from a raw run file written by
scripts/bench_speed.py: the tables, the settings, the machine, the date and
the changes listed under each table. Nothing is typed in by hand, and a test
(tests/test_bench_report.py) fails when the committed file differs from what
this script renders.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_speed import pct, replay_table, table  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "benchmarks"
OUT = ROOT / "BENCHMARKS.md"

NAMES = {
    "endpoint_ms": "endpoint",
    "feedback_ms": "feedback",
    "pointer_ms": "pointer",
    "action_ms": "action",
    "answer_ms": "answer",
    "done_ms": "done",
}


@dataclass(frozen=True)
class Step:
    run: str  # file name in benchmarks/, without .json
    title: str
    what: str  # what changed in the code, in words (no numbers)
    vs: str | None = None  # the run this one is compared with
    watch: tuple[tuple[str, str], ...] = ()  # (scenario or audio, key) to compare; "ok", "no_end" count runs


@dataclass(frozen=True)
class Section:
    title: str
    intro: str
    steps: tuple[Step, ...] = field(default_factory=tuple)


SECTIONS = (
    Section(
        "Speed: end of speech to what you see",
        "A spoken request goes through the brain's real wire, session, planner loop and safety gate, with stand-ins "
        "for speech to text, the model and the safety decider, and a simulated app as the client.",
        (
            Step("speed-baseline", "Baseline", "The code before the speed work."),
            Step(
                "speed-step2-target-feedback",
                "Target shown while the safety check decides",
                "A click's target is shown while the safety gate decides on it, instead of after.",
                vs="speed-baseline",
                watch=(("click", "pointer_ms"), ("click", "action_ms")),
            ),
            Step(
                "speed-step5-local-shortcuts",
                "Local shortcuts",
                "Find bar, back, forward, reload, new tab and undo run as one key press, with no model call.",
                vs="speed-step2-target-feedback",
                watch=(("find", "ok"), ("find", "action_ms")),
            ),
            Step(
                "speed-browser-only-shortcuts",
                "Browser shortcuts only in a browser",
                "Find, back, forward, reload and new tab run locally only in a known browser. The simulated app is "
                "not a browser, so this request goes to the model again.",
                vs="speed-step5-local-shortcuts",
                watch=(("find", "ok"), ("find", "action_ms")),
            ),
        ),
    ),
    Section(
        "Speed with the Codex planner: first request after launch",
        "The same requests with the Codex planner, on a stand-in for the Codex CLI (no model, no network). Every run "
        "starts a fresh app-server that waits the injected start time before it answers, like the first request "
        "after the app launches. The stand-in answers at once, so these runs carry no model time.",
        (
            Step("speed-codex-baseline", "Baseline", "The app-server starts on the first request."),
            Step(
                "speed-codex-step3-warm-provider",
                "App-server started when the session opens",
                "The app-server starts while you are still talking, so the first request does not wait for it.",
                vs="speed-codex-baseline",
                watch=(("search", "action_ms"), ("answer", "answer_ms"), ("click", "action_ms")),
            ),
        ),
    ),
    Section(
        "Frames to the model on a busy screen",
        "While the planner writes, the brain checks whether a screen change made its plan stale, by asking the "
        "safety decider about the new frame. A video, a ticker or an animated ad changes the screen all the time. "
        "These runs add an animated banner to the simulated app; the quiet runs check that nothing else moved. "
        "Frames to model counts the screenshots handed to any model call per run.",
        (
            Step(
                "speed-step9-before-busy",
                "Busy screen, before",
                "Every screen change during a turn sends its frame to the decider.",
            ),
            Step(
                "speed-step9-after-busy",
                "Busy screen, after",
                "A change inside an area that was already changing, with the element table unchanged, sends no "
                "frame. A change in a new area still sends its frame.",
                vs="speed-step9-before-busy",
                watch=(
                    ("search", "model_frames"),
                    ("answer", "model_frames"),
                    ("click", "model_frames"),
                    ("search", "done_ms"),
                ),
            ),
            Step("speed-step9-before", "Quiet screen, before", "The busy-screen baseline without the banner."),
            Step(
                "speed-step9-after",
                "Quiet screen, after",
                "The busy-screen code after the change, without the banner.",
                vs="speed-step9-before",
                watch=(("search", "model_frames"), ("search", "done_ms")),
            ),
        ),
    ),
    Section(
        "End of speech",
        "Only the energy endpoint (the hands-free path), no brain: every fixture recording plus two harder cases, "
        "fed in the app's chunk size with seeded room noise and a tail of silence. `pause` has a pause inside the "
        "request, `trailing` has words after a pause at the end, `scroll+fan` is followed by steady fan noise and "
        "`scroll+cough` by a cough. Cut off early counts runs that ended before the speech did; no end counts runs "
        "still listening when the tail ran out.",
        (
            Step("endpoint-baseline", "Baseline", "The energy endpoint before the noise escape."),
            Step(
                "endpoint-step4-endpointing",
                "Noise escape",
                "A steady sound well below the speech, held for a while, now ends the request.",
                vs="endpoint-baseline",
                watch=(("scroll+fan", "endpoint_ms"), ("scroll+fan", "no_end"), ("trailing", "cut_off")),
            ),
        ),
    ),
)


def load(name: str, runs_dir: Path) -> dict:
    return json.loads((runs_dir / f"{name}.json").read_text(encoding="utf-8"))


def command(args: dict) -> str:
    """The bench_speed.py command line that produced a run (defaults left out)."""
    parts = [".venv/bin/python scripts/bench_speed.py"]
    if args.get("replay"):
        parts.append("--replay")
    if args.get("planner") == "codex-stub":
        parts.append(f"--planner codex-stub --codex-start-ms {args['codex_start_ms']:.0f}")
    if args.get("busy_screen"):
        parts.append("--busy-screen")
        if args.get("busy_ms", 250) != 250:
            parts.append(f"--busy-ms {args['busy_ms']:.0f}")
    if args.get("scenario", "all") != "all":
        parts.append(f"--scenario {args['scenario']}")
    if args.get("runs", 30) != 30:
        parts.append(f"--runs {args['runs']}")
    if args.get("seed", 1) != 1:
        parts.append(f"--seed {args['seed']}")
    if args.get("endpoint", "vad") != "vad":
        parts.append(f"--endpoint {args['endpoint']}")
    return " ".join(parts)


def settings(data: dict) -> str:
    a = data["args"]
    unit = "audio" if a.get("replay") else "scenario"
    line = f"{a['runs']} runs per {unit}, seed {a['seed']}"
    if not a.get("replay"):
        planner = (
            f"Codex stand-in, app-server start {a['codex_start_ms']:.0f} ms"
            if a.get("planner") == "codex-stub"
            else f"model {a['ttft_ms']:.0f} ms to first token"
        )
        line += (
            f"; speech to text {a['stt_ms']:.0f} ms, {planner}, safety decision {a['decide_ms']:.0f} ms, "
            f"jitter ±{a['jitter'] * 100:.0f}%; the simulated app acknowledges in {a['exec_ms']:.0f} ms, "
            f"sends a frame {a['render_ms']:.0f} ms after a change and its element table {a['ax_ms']:.0f} ms "
            "after each frame"
        )
        if a.get("busy_screen"):
            line += f"; an animated banner changes every {a['busy_ms']:.0f} ms"
    return f"{line}. {data['machine']}, {data['date']}."


def _p50(runs: list[dict], key: str) -> float | None:
    return pct([r.get(key) for r in runs if not r.get("cut_off")], 0.5)


def _count(runs: list[dict], key: str) -> str:
    return f"{sum(1 for r in runs if r.get(key))}/{len(runs)}"


def changes(step: Step, data: dict, before: dict) -> list[str]:
    out = []
    for name, key in step.watch:
        old, new = before["results"].get(name), data["results"].get(name)
        if old is None or new is None:
            continue
        if key in ("ok", "no_end", "cut_off"):
            label = {"ok": "success", "no_end": "no end", "cut_off": "cut off early"}[key]
            out.append(f"- `{name}` {label}: {_count(old, key)} before, {_count(new, key)} now.")
            continue
        if key == "model_frames":  # a mean per run, as in the table
            a, b = (sum(r.get(key, 0) for r in rs) / max(1, len(rs)) for rs in (old, new))
            out.append(f"- `{name}` frames to model per run: {a:.1f} before, {b:.1f} now.")
            continue
        a, b = _p50(old, key), _p50(new, key)
        fmt = lambda v: "none" if v is None else f"{v:.0f} ms"  # noqa: E731
        out.append(f"- `{name}` {NAMES[key]} p50: {fmt(a)} before, {fmt(b)} now.")
    return out


def render(runs_dir: Path = RUNS) -> str:
    lines = [
        "# Benchmarks",
        "",
        "How long Freefall takes from the moment you stop talking to what you see: feedback, the first action and "
        "the first written answer. Everything here runs offline with no model, no network and no real input, so "
        "anyone can rerun it.",
        "",
        "```sh",
        "make bench-speed                                   # the speed tables",
        ".venv/bin/python scripts/bench_speed.py --planner codex-stub   # with the Codex planner",
        ".venv/bin/python scripts/bench_speed.py --replay   # end of speech only",
        "```",
        "",
        "Each table below was recorded on the code of its step; rerunning a command measures the code you have. "
        "The raw runs (every run, every clock) are in [`benchmarks/`](benchmarks/), and this page is "
        "rendered from them by `scripts/bench_report.py`: every number here comes from those files.",
        "",
        "Clocks, in ms from the end of speech (the last voiced audio of the recording):",
        "",
        "- **endpoint**: the request was ended (the energy endpoint, hands-free).",
        "- **feedback**: the first thing the overlay can show for this request: a status label, a target, ink, a "
        "confirmation or an answer.",
        "- **pointer**: the first feedback that shows where an action will land.",
        "- **action**: the first command that acts (click, type, press, scroll) was acknowledged by the client.",
        "- **answer**: the first written answer.",
        "- **done**: the task ended.",
        "- **frames to model** per run: the screenshots handed to any model call (planner and decider); `-` for "
        "runs recorded before frames were counted.",
        "- **planner calls** per run, and **success**: the simulated app ended in the expected state.",
        "",
        "Scenarios: `search` (type into a field, press a button, by element), `answer` (read the screen and answer), "
        "`scroll` (an instant command), `find` (open the find bar), `click` (a pixel click that waits for the safety "
        "decision).",
    ]
    for section in SECTIONS:
        lines += ["", f"## {section.title}", "", section.intro]
        for step in section.steps:
            data = load(step.run, runs_dir)
            render_table = replay_table if data["args"].get("replay") else table
            lines += [
                "",
                f"### {step.title}",
                "",
                step.what,
                "",
                f"`{command(data['args'])}`: {settings(data)} Raw: [`{step.run}.json`](benchmarks/{step.run}.json).",
                "",
                render_table(data["results"]),
            ]
            if step.vs:
                diff = changes(step, data, load(step.vs, runs_dir))
                if diff:
                    lines += ["", *diff]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if BENCHMARKS.md differs from the raw runs")
    args = ap.parse_args()
    text = render()
    if args.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print("BENCHMARKS.md is stale: run make bench-report", file=sys.stderr)
            return 1
        print("BENCHMARKS.md matches benchmarks/")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
