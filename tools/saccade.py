"""Whether the instrument sees the ocular dipole in cued saccades. Thin CLI
over intomind.analysis.saccade.

    python3 tools/saccade.py <label>

PASS requires: ch1/ch2 polarity inverted for both directions, sign reversing
with direction, deflection >= 50 uV, and a null sham.
"""
import pathlib as _pl, sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import context; context.bind()   # where this installation's captures are
import sys, pathlib
from intomind import analysis as A

#: Why a condition's cues were left out, in the order the page says them.
WHY_LEFT_OUT = (("gap_nearby", "near a gap"), ("gap_inside", "with a gap inside"),
                ("outside_recording", "outside the recording"))


def left_out(r, cond):
    """What follows a condition's count: how many of its cues the result's
    `left_out` says were left out, and why, in the page's words, each
    reason only where it holds any; nothing where none were, or where the
    result has no `left_out`, as an older library's has none."""
    lo = r.get("left_out")
    lo = lo.get(cond) if isinstance(lo, dict) else None
    why = [(lo.get(k), words) for k, words in WHY_LEFT_OUT] if isinstance(lo, dict) else []
    why = [(n, words) for n, words in why if isinstance(n, int) and not isinstance(n, bool) and n > 0]
    if not why:
        return ""
    return f" ({sum(n for n, _ in why)} left out: {', '.join(f'{n} {words}' for n, words in why)})"


r = A.saccade(sys.argv[1])
print(f"== {r['label']}   analysis v{r['analysis_version']}   "
      f"sha {r['capture_sha256'][:16]}…")
for cond, d in r["conditions"].items():
    chs = "  ".join(f"ch{i+1} {c['deflection_uv']:+8.1f} uV (snr {c['snr']:5.1f})"
                    for i, c in enumerate(d["channels"]))
    corr = d.get("ch1_ch2_corr")
    n = f"{d['n_trials']}{left_out(r, cond)}"
    print(f"  {cond:<6} n={n:<3} {chs}   corr={corr:+.3f}"
          if corr is not None else f"  {cond:<6} n={n:<3} {chs}")
# A condition every cue of which was left out is not among the conditions.
for cond in r["left_out"] if isinstance(r.get("left_out"), dict) else ():
    if cond not in r["conditions"] and left_out(r, cond):
        print(f"  {cond:<6} n=0{left_out(r, cond)}")
print("\n  criteria:")
for k, v in r["criteria"].items():
    print(f"    {'PASS' if v else 'FAIL'}  {k}")
print(f"\n  VERDICT: {r['verdict']}")
if r.get("failed_criteria"):
    print("  failed:", ", ".join(r["failed_criteria"]))
