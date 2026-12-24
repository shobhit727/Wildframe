"""A database error must not carry bound values into exported spans."""

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from wildframe_observability.span_privacy import RedactingSpanExporter


def test_sqlalchemy_error_exports_type_but_no_bound_values():
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(RedactingSpanExporter(exporter)))
    engine = create_engine("sqlite://")
    insert = text("INSERT INTO users VALUES (:email, :password_hash)")
    values = {"email": "alice@example.com", "password_hash": "hash-secret"}

    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE users (email TEXT UNIQUE, password_hash TEXT)"))
        conn.execute(insert, values)
        with pytest.raises(IntegrityError) as raised:
            with provider.get_tracer("t").start_as_current_span("register"):
                conn.execute(insert, values)
    assert "hash-secret" in str(raised.value)  # the leak is real without redaction

    (span,) = exporter.get_finished_spans()
    (event,) = span.events
    assert event.attributes["exception.type"] == "sqlalchemy.exc.IntegrityError"
    exported = f"{span.status.description} {dict(event.attributes)} {dict(span.attributes)}"
    assert "alice@example.com" not in exported
    assert "hash-secret" not in exported
