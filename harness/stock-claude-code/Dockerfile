FROM python:3.12.11-slim-bookworm@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7
# Unmodified native Claude Code, pinned and verified before installation.
ADD https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-2.1.331.tgz /tmp/claude.tgz
RUN echo 'cf2f8e381ee2d49eeb0a33683c1d99043ec402d4f412eb35c07fada2495918bd97a701f2c3e3ce19418ea4404113ac5ee449006165f31524d0dee0fc52d5a546  /tmp/claude.tgz' | sha512sum -c - \
    && mkdir /opt/claude \
    && tar -xzf /tmp/claude.tgz -C /opt/claude \
    && rm /tmp/claude.tgz \
    && ln -s /opt/claude/package/claude /usr/local/bin/claude \
    && claude --version
COPY agent.py dungeness_client.py /
