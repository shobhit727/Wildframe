"""Closed-loop load for one route (BENCH_ROUTE) or the whole mix ("mix"), no think time.

    locust -f benchmarks/locustfile.py --host https://localhost:8743 --headless -u 8 -r 8 -t 30s

Extends load-tests/: same gateway and Locust, but with the seeded users and every route.
Any unexpected status is a failure, so a fast error cannot count as throughput.
"""

import itertools
import json
import os
import random
from pathlib import Path

from locust import FastHttpUser, constant, task

import routes

WANTED = os.environ.get("BENCH_ROUTE", "mix")
# Page views are far more frequent than sign-ins.
WEIGHTS = {"browse": 20, "title": 20, "search": 10, "me": 15, "playback_update": 15, "sign_in": 1}
COUNTER = itertools.count()
PEOPLE = json.loads(Path(os.environ["BENCH_USERS"]).read_text())  # written by load.py


class Viewer(FastHttpUser):
    wait_time = constant(0)
    insecure = True

    def on_start(self):
        self.user = dict(PEOPLE[next(COUNTER) % len(PEOPLE)])

    def send(self, route):
        name, method, path, auth, kind = route
        headers = {"Authorization": f"Bearer {self.user['token']}"} if auth else {}
        with self.client.request(
            method, path.format(**self.user), headers=headers,
            json=routes.body(kind, self.user), name=name, catch_response=True,
        ) as reply:  # fmt: skip
            if reply.status_code != routes.EXPECT.get(name, 200):
                reply.failure(f"status {reply.status_code}")
                return
            if name == "refresh":
                self.user["refresh"] = reply.json()["refresh_token"]
            if name == "playback_start":
                self.user["session"] = reply.json()["id"]

    @task
    def request(self):
        if WANTED == "mix":
            weights = [WEIGHTS.get(r[0], 4) for r in routes.ROUTES]
            self.send(random.choices(routes.ROUTES, weights)[0])
        else:
            self.send(next(r for r in routes.ROUTES if r[0] == WANTED))
