"""Summarize a capture. Thin CLI over intomind.analysis.summary.

    python3 tools/analyze.py <label> [<label> ...]
"""
import pathlib as _pl, sys as _sys
_sys.path.insert(0, str(_pl.Path(__file__).resolve().parent.parent))
import context; context.bind()   # where this installation's captures are
import re, sys, pathlib

from intomind import analysis as A


def num(v, spec: str) -> str:
    """`v` written by the format `spec`, or a dash as wide where the
    analysis gave None, as it does for a number it could not compute."""
    if v is None:
        width = re.match(r"[+ -]?(\d*)", spec).group(1)
        return "—".rjust(int(width or 0))
    return format(v, spec)


def show(label):
    r = A.summary(label)
    m = r["meta"]
    # The run's bias setting, which the manifest keeps under protocol_params
    # where the run's setup gave one, as on a device that drives a bias
    # electrode, and nothing where it gave none.
    params = m.get("protocol_params")
    bias = params.get("bias") if isinstance(params, dict) else None
    # Whether the device measured the signal or generated it, as the
    # manifest's `synthetic` says, and nothing where it does not say, as a
    # recording made before the manifest kept it does not.
    synthetic = m.get("synthetic")
    signal = ("generated" if synthetic else "measured") if isinstance(synthetic, bool) else None
    print(f"== {label}  fs={num(r['fs'], '.3f')}  gain={m['gain']}  "
          f"{f'signal={signal}  ' if signal else ''}{f'bias={bias}  ' if isinstance(bias, str) and bias else ''}"
          f"n={r['n']}  contiguous={num(r['kept_frac'] * 100, '.1f')}%")
    for i, c in enumerate(r["channels"]):
        print(f"  ch{i+1}: DC={num(c['dc_uv'], '+10.1f')} uV  ac_rms={num(c['ac_rms_uv'], '9.2f')} uV  "
              f"pp/rms={num(c['pp_over_rms'], '5.2f')}  sat={num(c['saturation_pct'], '.2f')}%")
        print(f"        PSD 5-45={num(c['psd_5_45'], '9.4f')}  100-200={num(c['psd_100_200'], '9.4f')} "
              f" uV^2/Hz   rms(1-45)={num(c['rms_1_45_uv'], '8.2f')} uV")
        slope = c["slope_2_40"]
        print(f"        slope 2-40={num(slope, '+5.2f')}"
              f"{'  << white, not EEG' if slope is not None and abs(slope) < 0.3 else ''}"
              f"   peak={num(c['peak_hz'], '.2f')} Hz   PSD@60Hz={num(c['psd_60'], '.3f')}")
        print("        bands %: " + "  ".join(
            f"{k}={num(v, '.1f')}" for k, v in c["bands"].items()))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        for c in A.list_captures():
            print(f"  {c['label']:<45} n={c['n']:<7} gain={c['gain']}")
        sys.exit(0)
    for lb in sys.argv[1:]:
        show(lb); print()
