"""Real Windows 11 local hot-path benchmark for ATLAS (zero stub/fabricated numbers).

Run:
    .venv\\Scripts\\python.exe scripts/bench_atlas_speed.py
"""

from __future__ import annotations

import statistics
import time

from freefall.capture.displays_win import list_displays
from freefall.desktop import computer_use, safety_probe, uia_fast
from freefall.desktop.context import ContextEngine
from freefall.desktop.patterns import repair_command_transcript
from freefall.tools import windows_ops


def bench(label: str, fn, *, runs: int = 10) -> tuple[float, float]:
    # One warm-up call so cold init is excluded from steady-state p50/p95.
    fn()
    samples: list[float] = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    samples.sort()
    p50 = statistics.median(samples)
    p95 = samples[min(len(samples) - 1, int(round(0.95 * (len(samples) - 1))))]
    print(f"{label:34s} p50={p50:6.2f} ms  p95={p95:6.2f} ms  (n={runs})")
    return p50, p95


def main() -> None:
    print("ATLAS Windows 11 Local Hot-Path Benchmark (REAL measurements)")
    print("-" * 68)
    wins = windows_ops.list_windows()
    ctx = ContextEngine()
    bench("list_windows()", windows_ops.list_windows, runs=15)
    bench("list_displays()", list_displays, runs=15)
    bench("context.snapshot(force=True)", lambda: ctx.snapshot(force=True), runs=10)
    bench("context.snapshot() cached", ctx.snapshot, runs=15)
    bench("sensitive_window_active()", computer_use.sensitive_window_active, runs=10)
    bench("visible_sensitive_rects()", computer_use.visible_sensitive_rects, runs=10)
    bench("capture_region_gray(500, 500)", lambda: computer_use.capture_region_gray(500, 500), runs=10)
    bench("uia_fast.element_state_at()", lambda: uia_fast.element_state_at(500, 500), runs=8)
    if wins:
        fg = wins[0].hwnd
        bench("uia_fast.dump_ui_elements(fg)", lambda: uia_fast.dump_ui_elements(fg, max_elements=60, timeout_s=1.5), runs=6)
    bench("safety_probe.probe_action()", lambda: safety_probe.probe_action("click_at", {"x": 10, "y": 10}, label="Play"), runs=30)
    bench("repair_command_transcript()", lambda: repair_command_transcript("twist to crone"), runs=30)


if __name__ == "__main__":
    main()
