# SQL parser evaluation

Evaluation code, not part of the application. `evaluate.py` scores and times
`postgast` and `pglast`; `app_bench.py` times them inside the backend app over
HTTP. Results and recommendation: `docs/PHASE_1_REPORT.md`.

```bash
pip install postgast==0.5.0 pglast==8.9
python evaluate.py correctness postgast
python evaluate.py bench pglast
```
