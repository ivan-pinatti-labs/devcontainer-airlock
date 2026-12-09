# The adb broker: the only container given an Android device. It runs
# allowlisted commands on it for the workbench (docs/LAYERS.md, "Android
# devices"), the way the gh broker holds the GitHub token.
ARG BASE_IMAGE=localhost/airlock-base:local
# hadolint ignore=DL3006
FROM ${BASE_IMAGE}
USER 0:0
# adb talks to the device; aapt reads an APK's package name before it is
# installed. Both from Ubuntu's archive.
# hadolint ignore=DL3008
RUN apt-get update \
  && apt-get install -y --no-install-recommends adb aapt \
  && rm -rf /var/lib/apt/lists/*
COPY broker.py /usr/local/libexec/adb-broker/broker.py
COPY allowlist.json allowlist.supervised.json allowlist.unattended.json /etc/adb-broker/
USER 1000:1000
# adb keeps its key, the one the device was asked to trust, under HOME,
# which the host gives a volume of its own.
ENV HOME=/var/lib/adb-broker \
    ADB_BROKER_DIR=/run/adb-broker
LABEL org.opencontainers.image.source="https://github.com/ivan-pinatti-labs/devcontainer-airlock" \
      org.opencontainers.image.description="Holds an Android device and runs allowlisted adb commands on it for the ivan-pinatti-labs workbench." \
      org.opencontainers.image.licenses="Apache-2.0"
CMD ["python3", "/usr/local/libexec/adb-broker/broker.py"]
