"""Dashboard routes — thin controllers.

Each module owns one page (or the JSON/partial API). Routes fetch via the
read-only data layer, shape a small context, and render a template. No
prediction, edge, or calibration math lives here; that stays in the existing
modules. Routes never import ``engine/``, ``discovery/``, or ``niches/``.
"""
