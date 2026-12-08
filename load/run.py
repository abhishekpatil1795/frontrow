"""Run from the project root against the Compose test stack."""
import argparse
import json
import os
import subprocess
import time
from pathlib import Path

from booking.auth import token
from booking.db import engine, rows, sql

COMPOSE = ["docker", "compose", "-f", "compose.yaml", "-f", "compose.test.yaml"]


def seed(vus, iterations):
    with engine.begin() as db:
        event = sql(db, "INSERT INTO events (name) VALUES ('k6') RETURNING id").scalar_one()
        sql(db, "INSERT INTO seats (event_id, id) SELECT :event, generate_series(1, :count)",
            event=event, count=iterations)
        ids = sql(db, """
            INSERT INTO users (username, password_hash)
            SELECT 'k6-' || gen_random_uuid(), 'unused' FROM generate_series(1, :count)
            RETURNING id
        """, count=vus).scalars().all()
    return event, ",".join(token(user, False) for user in ids)


def confirmed_for(event):
    with engine.connect() as db:
        return sql(db, "SELECT count(*) FROM orders WHERE event_id = :event AND status = 'CONFIRMED'",
                   event=event).scalar_one()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vus", type=int, default=50)
    parser.add_argument("--iterations", type=int, default=300)
    parser.add_argument("--flush", action="store_true")
    args = parser.parse_args()
    event, tokens = seed(args.vus, args.iterations)
    env = dict(os.environ, EVENT_ID=str(event), BENCH_TOKENS=tokens, BENCH_VUS=str(args.vus),
               BENCH_ITERATIONS=str(args.iterations), PROVIDER_URL="http://provider:3101",
               PROVIDER_TOKEN=os.getenv("PROVIDER_TOKEN", "local-provider-control"))
    forwarded = ["EVENT_ID", "BENCH_TOKENS", "BENCH_VUS", "BENCH_ITERATIONS",
                 "PROVIDER_URL", "PROVIDER_TOKEN"]
    flags = [arg for key in forwarded for arg in ("-e", key)]
    target = Path("load/raw")
    target.mkdir(exist_ok=True)
    name = "redis-flush" if args.flush else "baseline"
    flushes = []
    with (target / f"{name}.log").open("w") as log, Path("load/booking.js").open() as script:
        with subprocess.Popen(
            [*COMPOSE, "run", "--rm", "-T", *flags, "k6", "run", "-"],
            env=env, stdin=script, stdout=log, stderr=subprocess.STDOUT,
        ) as process:
            while process.poll() is None:
                if args.flush and 0 < confirmed_for(event) < args.iterations:
                    before = confirmed_for(event)
                    result = subprocess.run(
                        [*COMPOSE, "exec", "-T", "redis", "redis-cli", "FLUSHDB"],
                        capture_output=True, check=True, text=True,
                    )
                    after = confirmed_for(event)
                    if result.stdout.strip() != "OK":
                        raise RuntimeError(result.stdout)
                    flushes.append({"confirmed_before": before, "confirmed_after": after})
                time.sleep(0.25)

    with engine.connect() as db:
        duplicates = [dict(r) for r in rows(db, Path("load/invariant.sql").read_text())]
        permanent = sql(db, "SELECT count(*) FROM confirmed_seats WHERE event_id = :event",
                        event=event).scalar_one()
    line = next((line for line in (target / f"{name}.log").read_text().splitlines()
                 if line.startswith("BOOKING_SUMMARY=")), "BOOKING_SUMMARY={}")
    summary = json.loads(line.split("=", 1)[1])
    result = {"event": event, "vus": args.vus, "scheduled_iterations": args.iterations,
              "confirmed_orders": confirmed_for(event), "confirmed_seats": permanent,
              "invariant_violations": duplicates, "redis_flushes": flushes,
              "k6_exit_code": process.returncode, "summary": summary}
    (target / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k not in {"summary", "redis_flushes"}},
                     indent=2))
    print(f"Redis flushes recorded: {len(flushes)}; details: {target / (name + '.json')}")
    assert process.returncode == 0
    assert not duplicates
    assert result["confirmed_orders"] == permanent == args.iterations
    if args.flush:
        assert any(f["confirmed_after"] < args.iterations for f in flushes)


if __name__ == "__main__":
    main()
