# The Ubuntu 24.04 machine of .github/workflows/ci.yml, for scripts/ci-local/run.sh.
FROM mcr.microsoft.com/playwright:v1.66.1-noble

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install --yes --no-install-recommends \
    aria2 ffmpeg xvfb xauth xclip sway kwin-wayland wl-clipboard dbus libnss3-tools \
    iproute2 openssl git curl xz-utils sudo \
    && rm -rf /var/lib/apt/lists/*

# Stock Firefox ESR: the lab drives a real profile, and noble's own package is a snap.
RUN curl -fsSL "https://download.mozilla.org/?product=firefox-esr-latest-ssl&os=linux64" \
    | tar -xJ -C /opt && ln -s /opt/firefox/firefox /usr/local/bin/firefox

RUN npm install --global pnpm@11 \
    && npm install --prefix /opt/playwright playwright-core@1.66.1

# What a GitHub runner has and this image does not. KWin loses its file capability, because a
# container may not grant it and the kernel then refuses to start the program.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install --yes --no-install-recommends \
    libglib2.0-bin gsettings-desktop-schemas dconf-gsettings-backend python3-pip libcap2-bin \
    squashfs-tools \
    && rm -rf /var/lib/apt/lists/* && setcap -r /usr/bin/kwin_wayland

# For the tests that unpack archives.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install --yes --no-install-recommends \
    7zip zstd libarchive-tools \
    && rm -rf /var/lib/apt/lists/*

COPY uv /usr/local/bin/uv

# Tests that depend on file permissions would pass or fail wrongly as root. The user id is the one
# in Dockerfile.build, because both images share the cache volume.
ARG UID=1000
RUN if getent passwd "$UID"; then userdel --remove "$(id --name --user "$UID")"; fi \
    && useradd --create-home --uid "$UID" runner \
    && echo "runner ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/runner \
    && install -d -o runner -g runner /cache /work \
    && install -d -m 700 -o runner -g runner /run/user/runner

USER runner
ENV XDG_RUNTIME_DIR=/run/user/runner \
    XDG_CACHE_HOME=/cache/xdg \
    UV_CACHE_DIR=/cache/uv \
    UV_LINK_MODE=copy \
    PLAYWRIGHT_CORE=/opt/playwright/node_modules/playwright-core \
    NEXT_TELEMETRY_DISABLED=1
WORKDIR /work
