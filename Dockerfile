FROM docker:29-cli AS docker

FROM python:3.13-alpine
LABEL org.opencontainers.image.source=https://github.com/joel/belay
LABEL org.opencontainers.image.description="Careful updates for Docker Compose services"
LABEL org.opencontainers.image.licenses=MIT
COPY --from=docker /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
RUN apk add --no-cache tzdata
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY belay ./belay
RUN pip install --no-cache-dir --root-user-action=ignore '.[web]' && rm -rf /app && mkdir /data && chown 10001:10001 /data
WORKDIR /
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["belay"]
CMD ["web"]
