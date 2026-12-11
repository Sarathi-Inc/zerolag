# The hosted stack (docker-compose.coolify.yml) bakes the settings in: Coolify turns a
# bind-mounted repo file into an empty directory, so SearXNG would find no settings.
FROM searxng/searxng:2026.11.26-b5605b8f2
COPY settings.yml /etc/searxng/settings.yml
