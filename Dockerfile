# The image of ErrorEngine, which compose.yaml builds and starts (docs/installation.md, Docker)
FROM python:3.13-slim

# Debian packages to add, named in compose.override.yaml: for IBM i it is Java, default-jre-headless
# (docs/ibmi-driver.md), which installs only if there is the folder of the manuals, missing in this image
ARG PACKAGES=""
RUN if [ -n "$PACKAGES" ]; then \
        mkdir -p /usr/share/man/man1 && apt-get update \
        && apt-get install -y --no-install-recommends $PACKAGES && rm -rf /var/lib/apt/lists/*; \
    fi

# The database drivers are those of requirements-override.txt if it exists, otherwise those of requirements-drivers.txt
WORKDIR /app
COPY requirements*.txt ./
RUN drivers=requirements-drivers.txt; \
    if [ -f requirements-override.txt ]; then drivers=requirements-override.txt; fi; \
    pip install --no-cache-dir --root-user-action=ignore -r requirements.txt -r $drivers

# The code belongs to root, and everyone can read it whatever its permissions outside. The user that runs it writes only
# in /data, the volume with the settings of the first start, the database, its backups and the log
COPY --chmod=755 . .
RUN useradd --uid 1000 errorengine \
    && install -d -o errorengine -g errorengine /data /data/instance /data/logs \
    && ln -s /data/.env /data/instance /data/logs .
USER errorengine
VOLUME /data

EXPOSE 5000
HEALTHCHECK --start-period=30s --timeout=10s \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/api/health')"]
ENTRYPOINT ["python", "serve.py", "--in-container"]
