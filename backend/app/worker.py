"""Optional Redis worker: python -m app.worker

Without REDIS_URL the API executes eval runs in-process (demo fallback).
With REDIS_URL (e.g. Upstash free tier) runs are queued to Redis and this
worker executes them. Same execute_run body either way.
"""
import json
import os
import time


def main():
    import redis as redis_lib
    from .db import Base, engine
    from .main import execute_run

    Base.metadata.create_all(bind=engine)
    client = redis_lib.from_url(os.environ["REDIS_URL"])
    print("agentwise worker listening on agentwise:eval_runs")
    while True:
        item = client.blpop("agentwise:eval_runs", timeout=5)
        if not item:
            continue
        payload = json.loads(item[1])
        execute_run(payload["run_id"], payload.get("outputs") or {})


if __name__ == "__main__":
    main()
