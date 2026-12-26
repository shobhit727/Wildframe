"""A fake Stripe at the HTTP boundary: the real SDK runs, only the socket is replaced."""

import json
from urllib.parse import parse_qsl, urlsplit

import stripe


class FakeStripe(stripe.HTTPClient):
    """In-memory subscriptions behind the SDK's transport.

    ``subs`` maps id -> subscription dict. ``fail`` is ``None``, ``"timeout"`` or an
    HTTP status applied to every request whose method is in ``fail_on``.
    ``on_request`` runs inside each request (on the calling thread).
    """

    name = "fake"

    def __init__(self) -> None:
        super().__init__()
        self.subs: dict[str, dict] = {}
        self.invoices: dict[str, str] = {}
        self.calls: list[tuple[str, str, dict, dict]] = []
        self.fail: str | int | None = None
        self.fail_on: tuple[str, ...] = ("get", "post")
        self.fail_ids: set[str] = set()
        self.on_request = None
        self.sessions: dict[str, dict] = {}
        self.by_key: dict[str, str] = {}
        self.customers: dict[str, dict] = {}  # id -> metadata
        self.deleted_customers: set[str] = set()
        self.page = 100
        self.charges: dict[str, dict] = {}
        self.invoice_subs: dict[str, str] = {}
        self.invoice_ends: dict[str, int] = {}  # service period end of the line
        self.refunds: list[dict] = []
        self.disputes: list[dict] = []
        self.open_invoices: dict[str, dict] = {}  # id -> {"subscription", "auto_advance"}

    def add(self, sub_id: str, status: str = "active", user_id=None, **extra) -> dict:
        self.subs[sub_id] = {
            "id": sub_id,
            "object": "subscription",
            "status": status,
            "cancel_at_period_end": False,
            "current_period_end": 2_000_000_000,
            "created": 1_600_000_000,
            "metadata": {"user_id": str(user_id)} if user_id else {},
            "customer": f"cus_{user_id}" if user_id else f"cus_{sub_id}",
            **extra,
        }
        return self.subs[sub_id]

    def request(self, method, url, headers, post_data=None):
        """``on_request`` runs after the answer is fixed, before the caller gets it."""
        reply = self._answer(method, url, headers, post_data)
        if self.on_request:
            self.on_request(method, urlsplit(url).path)
        return reply

    def _answer(self, method, url, headers, post_data=None):
        parts = urlsplit(url)
        params = dict(parse_qsl(parts.query)) | dict(parse_qsl(post_data or ""))
        self.calls.append((method, parts.path, params, dict(headers)))
        sub_id = parts.path.removeprefix("/v1/subscriptions/")
        if self.fail and method in self.fail_on and (not self.fail_ids or sub_id in self.fail_ids):
            if self.fail == "timeout":
                raise stripe.error.APIConnectionError("timed out", should_retry=False)
            return self._reply(self.fail, {"error": {"message": "boom", "type": "api_error"}})
        if parts.path == "/v1/invoices" and method == "get":
            data = [
                {"id": i, "object": "invoice"}
                for i, inv in self.open_invoices.items()
                if inv["subscription"] == params["subscription"]
            ]
            return self._reply(200, {"object": "list", "data": data, "has_more": False})
        if parts.path in ("/v1/refunds", "/v1/disputes") and method == "get":
            data = self.refunds if parts.path.endswith("refunds") else self.disputes
            return self._reply(200, {"object": "list", "data": data, "has_more": False})
        if parts.path.startswith("/v1/charges/"):
            return self._reply(200, self.charges[parts.path.rsplit("/", 1)[1]])
        if parts.path.startswith("/v1/refunds/"):
            name = parts.path.rsplit("/", 1)[1]
            return self._reply(200, {"id": name, "object": "refund"})
        if method == "delete" and sub_id in self.subs:
            self.subs[sub_id]["status"] = "canceled"
            return self._reply(200, self.subs[sub_id])
        if parts.path.startswith("/v1/invoices/") and method == "post":
            name = parts.path.rsplit("/", 1)[1]
            self.open_invoices[name]["auto_advance"] = params["auto_advance"].lower() == "true"
            return self._reply(200, {"id": name, "object": "invoice"})
        if parts.path.startswith("/v1/invoices/"):
            name = parts.path.rsplit("/", 1)[1]
            body = {"id": name, "customer": self.invoices.get(name)}
            line = {"period": {"start": 0, "end": self.invoice_ends.get(name, 2_000_000_000)}}
            body["lines"] = {"object": "list", "data": [line]}
            return self._reply(200, body | {"subscription": self.invoice_subs.get(name)})
        if parts.path == "/v1/customers" and method == "post":
            user = params["metadata[user_id]"]
            return self._reply(200, {"id": f"cus_{user}", "object": "customer"})
        if parts.path == "/v1/subscriptions" and method == "get":
            customer = params.get("customer")
            if customer in self.deleted_customers:
                error = {"message": "No such customer", "code": "resource_missing"}
                return self._reply(404, {"error": error})
            data = [
                s
                for s in self.subs.values()
                if (s["customer"] == customer if customer else s["status"] != "canceled")
                and (customer is None or params.get("status") == "all" or s["status"] != "canceled")
            ]
            after = params.get("starting_after")
            if after:
                data = data[[s["id"] for s in data].index(after) + 1 :]
            page = {"object": "list", "url": "/v1/subscriptions", "data": data[: self.page]}
            return self._reply(200, page | {"has_more": len(data) > self.page})
        if parts.path.startswith("/v1/customers/"):
            name = parts.path.rsplit("/", 1)[1]
            if name in self.deleted_customers:
                return self._reply(200, {"id": name, "object": "customer", "deleted": True})
            return self._reply(
                200, {"id": name, "object": "customer", "metadata": self.customers.get(name, {})}
            )
        if parts.path.startswith("/v1/checkout/sessions/") and parts.path.endswith("/expire"):
            session = self.sessions[parts.path.split("/")[-2]]
            session["status"] = "expired"
            return self._reply(200, session)
        if parts.path.startswith("/v1/checkout/sessions/"):
            return self._reply(200, self.sessions[parts.path.rsplit("/", 1)[1]])
        if parts.path == "/v1/checkout/sessions" and method == "post":
            key = {k.lower(): v for k, v in headers.items()}.get("idempotency-key")
            sid = self.by_key.get(key) if key else None
            if not sid:
                sid = f"cs_{len(self.sessions) + 1}"
                self.sessions[sid] = {
                    "id": sid,
                    "object": "checkout.session",
                    "status": "open",
                    "url": f"https://checkout.test/{sid}",
                    "subscription": None,
                }
                if key:
                    self.by_key[key] = sid
            return self._reply(200, self.sessions[sid])
        if parts.path == "/v1/checkout/sessions":
            wanted = params.get("subscription")
            data = [s for s in self.sessions.values() if wanted and s.get("subscription") == wanted]
            return self._reply(200, {"object": "list", "data": data, "has_more": False})
        if sub_id in self.subs:
            sub = self.subs[sub_id]
            if method == "post" and "cancel_at_period_end" in params:
                sub["cancel_at_period_end"] = params["cancel_at_period_end"].lower() == "true"
            return self._reply(200, sub)
        return self._reply(
            404, {"error": {"message": "No such subscription", "code": "resource_missing"}}
        )

    @staticmethod
    def _reply(code, body):
        return json.dumps(body), code, {}

    def close(self):
        pass


def install(monkeypatch) -> FakeStripe:
    fake = FakeStripe()
    monkeypatch.setattr(stripe, "default_http_client", fake)
    monkeypatch.setattr(stripe, "api_key", "sk_test_fake")
    monkeypatch.setattr(stripe, "max_network_retries", 0)
    return fake
