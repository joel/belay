FROM python:3.13-alpine
ARG V
ENV APP_VERSION=$V PYTHONUNBUFFERED=1
LABEL org.opencontainers.image.version=$V
COPY server.py /
CMD ["python", "/server.py"]
