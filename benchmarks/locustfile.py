"""Closed-loop load for one route (BENCH_ROUTE) or the whole mix ("mix"), no think time.

    locust -f benchmarks/locustfile.py --host https://localhost:8743 --headless -u 8 -r 8 -t 30s

Extends load-tests/: same gateway and Locust, but with the seeded users and every route.
Any unexpected status is a failure, so a fast error cannot count as throughput.
"""

import itertools
import os
import random

from locust import FastHttpUser, constant, task

import routes
import seed_ids

WANTED = os.environ.get("BENCH_ROUTE", "mix")
# Page views are far more frequent than sign-ins.
WEIGHTS = {"browse": 20, "title": 20, "search": 10, "me": 15, "playback_update": 15, "sign_in": 1}
COUNTER = itertools.count()


class Viewer(FastHttpUser):
    wait_time = constant(0)
    insecure = True

    def on_start(self):
        n = next(COUNTER) % seed_ids.LOAD_USERS
        self.user = {"email": seed_ids.email(n), "uid": seed_ids.uid("user", n),
                     "title": seed_ids.uid("title", 1001 + n * 7)}  # fmt: skip
        data = self.client.post(
            "/auth/api/v1/auth/login",
            json=routes.body("login", self.user),
            name="setup",
        ).json()
        self.user.update(token=data["access_token"], refresh=data["refresh_token"])
        self.send(next(r for r in routes.ROUTES if r[0] == "playback_start"), "setup")

    def send(self, route, label=None):
        name, method, path, auth, kind = route
        headers = {"Authorization": f"Bearer {self.user['token']}"} if auth else {}
        with self.client.request(
            method, path.format(**self.user), headers=headers,
            json=routes.body(kind, self.user), name=label or name, catch_response=True,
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
