# Multi-stage Docker build for Cross-Exchange Arbitrage System

# Stage 1: Builder - Install dependencies
FROM python:3.11-slim as builder

WORKDIR /app

# Install system dependencies
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
    gcc \
    postgresql-client \
    && rm -rf /var/lib/apt/lists/*

# Copy dependency files
COPY pyproject.toml requirements.txt ./

# Install Python dependencies
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Stage 2: Development - Full development environment
FROM python:3.11-slim as development

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy all source code (for development with hot reload)
COPY . .

# Set Python to run in unbuffered mode (logs appear immediately)
ENV PYTHONUNBUFFERED=1

# Run application
CMD ["python", "-m", "arbitrage.main"]

# Stage 3: Production - Minimal production image
FROM python:3.11-slim as production

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy only necessary application code (no tests, no dev files)
COPY arbitrage ./arbitrage
COPY config ./config

# Create non-root user for security
RUN useradd -m -u 1000 arbitrage && \
    chown -R arbitrage:arbitrage /app

# Switch to non-root user
USER arbitrage

# Health check - ping the /health endpoint
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import requests; requests.get('http://localhost:8080/health')" || exit 1

# Set Python to run in unbuffered mode
ENV PYTHONUNBUFFERED=1

# Run application
CMD ["python", "-m", "arbitrage.main"]
