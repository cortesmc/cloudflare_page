# Local development image: runs the Worker with `pywrangler dev` (local D1, no Cloudflare account needed).
# Deploys still go through GitHub Actions / `uv run pywrangler deploy`; this image is not used for them.
FROM node:22-bookworm-slim

# workerd (the local Workers runtime) needs system CA certificates.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

# Python 3.13: some dev tools (pyjson5) have no prebuilt Linux wheel for 3.14 yet.
ENV UV_PYTHON=3.13 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    WRANGLER_SEND_METRICS=false

WORKDIR /app

# Dependencies first, so code changes don't re-download them.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen && npx --yes wrangler --version

COPY . .

EXPOSE 8787

# Apply the (idempotent) schema to the local D1, then start the dev server on all interfaces.
# Without a .dev.vars the example one is used (party code "prueba").
CMD ["sh", "-c", "[ -f .dev.vars ] || cp .dev.vars.example .dev.vars; uv run pywrangler d1 execute joaquin-cumple --local --file=schema.sql && exec uv run pywrangler dev --ip 0.0.0.0 --port 8787"]
