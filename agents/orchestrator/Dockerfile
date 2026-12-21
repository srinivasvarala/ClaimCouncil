# ClaimCouncil orchestrator agent: ARM64 image for AgentCore Runtime (build context = repo root, see
# .dockerignore). Dependencies come from uv.lock (the 'agents' group), so the image matches CI.
FROM public.ecr.aws/docker/library/python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.13.9 \
 && uv export --frozen --no-default-groups --group agents --no-hashes --no-emit-project -o /tmp/req.txt \
 && uv pip install --system --no-cache -r /tmp/req.txt \
 && pip uninstall -y uv && rm -f /tmp/req.txt

COPY agents ./agents
COPY config/models.yaml ./config/models.yaml
COPY mcp_servers/__init__.py ./mcp_servers/__init__.py
COPY mcp_servers/common/__init__.py ./mcp_servers/common/__init__.py
COPY mcp_servers/common/limits.py ./mcp_servers/common/limits.py

RUN useradd --system --uid 10001 --no-create-home app && chown -R app /app
USER app

EXPOSE 8080
# ADOT: spans to CloudWatch (spec 4.8). Runtime supplies the OTEL_* settings; see ADR 0006.
CMD ["opentelemetry-instrument", "python", "-m", "agents.orchestrator.app"]
