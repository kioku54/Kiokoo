# Caddy with the rate-limit plugin (architecture Part II §7: "rate limiting (plugin needed)").
#   docker build -t kioku-caddy deploy/caddy
# The plugin has no recent tagged release; pin a commit and bump it deliberately.
ARG CADDY_VERSION=2.11.9
ARG CADDY_RATELIMIT_REF=5625512f24f6f59d6f64fb3aafe5eecff0b286db

FROM caddy:${CADDY_VERSION}-builder AS builder
ARG CADDY_RATELIMIT_REF
RUN xcaddy build --with github.com/mholt/caddy-ratelimit@${CADDY_RATELIMIT_REF}

FROM caddy:${CADDY_VERSION}
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
COPY Caddyfile /etc/caddy/Caddyfile
# Fail the build if the plugin is missing.
RUN caddy list-modules | grep -q '^http.handlers.rate_limit$'
