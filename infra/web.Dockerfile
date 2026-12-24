# SentinelML web (Next.js standalone server). Build context: repository root.
FROM node:24-bookworm-slim AS build
ENV NEXT_TELEMETRY_DISABLED=1
RUN corepack enable && corepack prepare pnpm@10.34.10 --activate
WORKDIR /web
COPY apps/web/package.json apps/web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY apps/web ./
# Rewrites are compiled into the standalone build, so the API address is a build argument.
ARG SENTINEL_API_INTERNAL_URL=http://api:8000
ENV SENTINEL_API_INTERNAL_URL=${SENTINEL_API_INTERNAL_URL}
# public/ may be empty, and Git does not keep empty folders: create it so a fresh clone builds.
RUN mkdir -p public && pnpm build

FROM node:24-bookworm-slim AS run
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3000
WORKDIR /app
COPY --from=build --chown=node:node /web/.next/standalone ./
COPY --from=build --chown=node:node /web/.next/static ./.next/static
COPY --from=build --chown=node:node /web/public ./public
USER node
EXPOSE 3000
CMD ["node", "server.js"]
