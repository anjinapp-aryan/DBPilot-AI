"""Run the gate inside the real backend app and time it over HTTP.

The probe route is added here only; the shipped application is unchanged.
Run from a directory that contains both ``app/`` (backend) and this file:

    python app_bench.py postgast|pglast
"""

import statistics
import sys
import threading
import time

import httpx
import uvicorn
from evaluate import BENCH, load_parser, validate
from pydantic import BaseModel

from app.main import app
from app.middleware.rate_limit import limiter


class Probe(BaseModel):
    sql: str


parse = load_parser(sys.argv[1])


@app.post("/_parser_probe")
@limiter.exempt
async def probe(payload: Probe) -> dict[str, str | None]:
    return {"rejected": validate(parse, payload.sql)}


server = uvicorn.Server(uvicorn.Config(app, port=8765, log_level="error"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.05)

with httpx.Client(base_url="http://127.0.0.1:8765", timeout=60) as client:
    for label, sql in BENCH.items():
        samples = []
        for _ in range(100):
            begin = time.perf_counter()
            assert client.post("/_parser_probe", json={"sql": sql}).json() == {"rejected": None}
            samples.append(1000 * (time.perf_counter() - begin))
        samples.sort()
        print(
            f"   HTTP {label:18} median {statistics.median(samples):7.2f} ms"
            f"  p95 {samples[94]:7.2f} ms"
        )

with open("/proc/self/status") as status:
    print("   peak memory", next(line.split(":")[1].strip() for line in status if "VmHWM" in line))
server.should_exit = True
