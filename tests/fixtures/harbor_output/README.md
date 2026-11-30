# Recorded Harbor 0.25.0 output (Gate 1, 28 Nov 2026)

Derived from real `harbor run` jobs of `tests/fixtures/sample_task/click-00-manual-sample`
(`nop` -> 0.0, `oracle` -> 1.0) on Windows + Docker Desktop. Directory structure, `result.json`,
`config.json`, `lock.json`, `job.log`, `trial.log`, `reward.txt` and `verifier_summary.json` are
verbatim (LF-normalized; the local absolute path in `trial_uri` replaced by `/workspace/...`).
`test_results.json` and `pytest.log` are trimmed excerpts. Harbor's empty `agent/` and
`artifacts/logs/` directories are omitted because Git cannot store empty directories.
Used by `tests/test_harbor_runner.py`; do not hand-edit values.
