# Multi-stage Dockerfile for Auth Service

# Stage 1: Builder
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS builder

WORKDIR /build

# Install build dependencies - added build-essential and libffi-dev for asyncpg
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    pkg-config \
    libsasl2-dev \
    libssl-dev \
    build-essential \
    libffi-dev \
    && rm -rf /var/lib/apt/lists/*

# Install dependencies with pip (gunicorn is the production server)
COPY services/auth-service/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir "gunicorn==23.0.0"

# Stage 2: Development
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS development

# The pinned base lags Debian security updates.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Copy Python dependencies from builder
COPY --from=builder /usr/local/lib/python3.13/site-packages /usr/local/lib/python3.13/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application code
COPY services/auth-service /app

# Copy SDK directly into app
COPY packages/sdk/wildframe_observability /app/wildframe_observability
COPY packages/sdk/wildframe_events /app/wildframe_events
COPY packages/sdk/wildframe_compliance/wildframe_compliance /app/wildframe_compliance
COPY packages/sdk/wildframe_auth/wildframe_auth /app/wildframe_auth

# Create logs directory
RUN mkdir -p logs

# Health check
HEALTHCHECK --interval=10s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8001/health || exit 1

# Run application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]

# Stage 3: Production
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS production

# The pinned base lags Debian security updates.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Create non-root user
RUN useradd -m -u 1000 appuser

# Copy Python dependencies from builder
COPY --from=builder /usr/local/lib/python3.13/site-packages /usr/local/lib/python3.13/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Remove pip (package manager) from the final image
RUN rm -f /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.13 \
    && rm -rf /usr/local/lib/python3.13/site-packages/pip \
    /usr/local/lib/python3.13/site-packages/pip-*.dist-info

# Copy application code
COPY services/auth-service /app

# Copy SDK directly into app
COPY packages/sdk/wildframe_observability /app/wildframe_observability
COPY packages/sdk/wildframe_events /app/wildframe_events
COPY packages/sdk/wildframe_compliance/wildframe_compliance /app/wildframe_compliance
COPY packages/sdk/wildframe_auth/wildframe_auth /app/wildframe_auth

# Create logs directory and set permissions
RUN mkdir -p logs && chown -R appuser:appuser /app

# Runtime tuning: no bytecode writes (read-only-rootfs friendly), unbuffered output
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Switch to non-root user
USER appuser

# Health check (stdlib urllib — no curl required in the image)
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://localhost:8001/health', timeout=5).read()"]

# Expose port
EXPOSE 8001

# Run with gunicorn for production
# Longer than any client keeps an idle connection (httpx: 5 s), or a request can meet a closing one.
CMD ["gunicorn", \
     "--workers", "4", \
     "--keep-alive", "20", \
     "--worker-class", "uvicorn.workers.UvicornWorker", \
     "--bind", "0.0.0.0:8001", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "--log-level", "info", \
     "app.main:app"]
