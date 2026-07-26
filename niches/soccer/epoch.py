"""The soccer model epoch — which generation of the model produced a row.

Single responsibility: name the current epoch, so every learning read
(calibration, attribution, the data audit, the track record) is scoped to
outcomes THIS model produced and never a predecessor's.

Bump rule (identical to basketball's): increment when a change makes past
settled rows unrepresentative of how the model now prices — a new factor in
the projection, a changed minutes model, a re-specified prop. Do NOT bump for
bug fixes, copy changes, or new surfaces.

  1 — launch (2026-27 season): per-90 rates blended from prior season and
      shrunk toward positional baselines, expected-minutes with rotation
      risk, 3-way game script, per-stat opponent environment.
"""

MODEL_EPOCH = 1
