FROM python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7
# The harness owns its dependencies; the VM provides no Codex-specific base.
ADD https://github.com/openai/codex/releases/download/rust-v0.167.1/codex-package-aarch64-unknown-linux-musl.tar.gz /tmp/codex-package.tar.gz
RUN echo 'ef3e1443a7795d596f1601a533d7225a1030488d60c965af1f0610ab95889031  /tmp/codex-package.tar.gz' | sha256sum -c - \
    && mkdir /opt/codex \
    && tar -xzf /tmp/codex-package.tar.gz -C /opt/codex \
    && rm /tmp/codex-package.tar.gz \
    && useradd --uid 10000 --create-home --shell /bin/bash harness \
    && /opt/codex/bin/codex --version
COPY LICENSE /opt/codex/LICENSE
ENV PATH="/opt/codex/bin:/opt/codex/codex-path:${PATH}"
COPY agent.py dungeness_client.py /
