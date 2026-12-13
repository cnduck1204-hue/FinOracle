FROM node:24-alpine AS builder
WORKDIR /app
COPY package.json package-lock.json ./
ARG NPM_REGISTRY=https://registry.npmjs.org
RUN --mount=type=cache,target=/root/.npm \
    if [ "$NPM_REGISTRY" != "https://registry.npmjs.org" ]; then \
      sed -i "s|https://registry.npmjs.org|$NPM_REGISTRY|g" package-lock.json; \
    fi && sh -eu -c ' \
      for attempt in 1 2 3 4 5; do \
        if npm ci --registry="$NPM_REGISTRY" --no-audit --no-fund \
          --maxsockets=6 --fetch-retries=5 --fetch-timeout=30000 \
          --fetch-retry-mintimeout=2000 --fetch-retry-maxtimeout=10000; then \
          exit 0; \
        fi; \
        echo "npm ci attempt $attempt failed, retrying with cache..." >&2; \
        sleep 2; \
      done; \
      exit 1'
COPY . .
ARG VITE_API_BASE_URL=/api/v1
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
RUN npm run build && node scripts/nginx-config.ts

FROM nginxinc/nginx-unprivileged:stable-alpine AS runtime
COPY --from=builder /app/nginx.generated.conf /etc/nginx/conf.d/default.conf
COPY --from=builder /app/dist /usr/share/nginx/html
EXPOSE 8080
