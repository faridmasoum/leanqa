"""Load and stress testing: many simulated visitors sending requests to the app at once.

``model`` holds what a test asks for (kind, users, stages, thresholds), ``metrics`` what was measured, and
``engine`` runs the visitors. ``run`` connects a test to a LeanQA run, so the same tools pause, resume, cancel and
report it.
"""
