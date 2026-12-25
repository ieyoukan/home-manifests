# syntax=docker/dockerfile:1
# 開発用 Workspace のイメージ。システムのツールだけを入れる。
# Claude Code・Codex・Hermes はホーム（PVC）に入れ、ログインと自動更新をそこで保つ（devbox-setup）。
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09

ARG GO_VERSION=1.27.5
ARG GO_SHA256=174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91
ARG NODE_VERSION=26.15.1
ARG NODE_SHA256=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
ARG CODE_SERVER_VERSION=4.151.0
ARG CODE_SERVER_SHA256=e1b6f213383e0c5021ee5652a68769b99879fbdcc01cc0eac01a16967143be01
ARG GH_VERSION=2.108.0
ARG GH_SHA256=76a64c047e63e296c7dc193ec56918dd852b6da8f1dbeeab5e60eb1faed01b7f
# 公開リポジトリの pre-commit（scripts/check-secrets.py）が使う。
ARG GITLEAKS_VERSION=8.30.1
ARG GITLEAKS_SHA256=551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb
ARG DEV_USER=youkan

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    TZ=Asia/Tokyo

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      bash-completion build-essential ca-certificates curl dnsutils file git git-lfs htop \
      iproute2 iputils-ping jq less libatomic1 locales lsof make man-db nano netcat-openbsd \
      openssh-client openssh-server procps python3 python3-pip python3-venv ripgrep rsync \
      sudo supervisor tini tmux tzdata unzip vim wget xz-utils zip zstd \
 && rm -rf /var/lib/apt/lists/*

RUN curl -fsSLo /tmp/go.tgz "https://go.dev/dl/go${GO_VERSION}.linux-amd64.tar.gz" \
 && echo "${GO_SHA256}  /tmp/go.tgz" | sha256sum -c - \
 && tar -C /usr/local -xzf /tmp/go.tgz \
 && rm /tmp/go.tgz

# code-server の前に置く Cloudflare Access の JWT の検査（標準ライブラリだけ。テストは CI の verify で実行）。
COPY access-proxy /tmp/access-proxy
RUN cd /tmp/access-proxy \
 && CGO_ENABLED=0 GOTOOLCHAIN=local /usr/local/go/bin/go build -trimpath -ldflags='-s -w' -o /usr/local/bin/devbox-access-proxy . \
 && /usr/local/go/bin/go clean -cache \
 && rm -rf /tmp/access-proxy /root/go /root/.cache

RUN curl -fsSLo /tmp/node.tar.xz "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" \
 && echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c - \
 && mkdir /tmp/node \
 && tar -C /tmp/node --strip-components=1 --no-same-owner -xJf /tmp/node.tar.xz \
 && cp -r /tmp/node/{bin,include,lib,share} /usr/local/ \
 && rm -rf /tmp/node /tmp/node.tar.xz

RUN curl -fsSLo /tmp/code-server.deb "https://github.com/coder/code-server/releases/download/v${CODE_SERVER_VERSION}/code-server_${CODE_SERVER_VERSION}_amd64.deb" \
 && echo "${CODE_SERVER_SHA256}  /tmp/code-server.deb" | sha256sum -c - \
 && curl -fsSLo /tmp/gh.deb "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.deb" \
 && echo "${GH_SHA256}  /tmp/gh.deb" | sha256sum -c - \
 && apt-get update \
 && apt-get install -y --no-install-recommends /tmp/code-server.deb /tmp/gh.deb \
 && rm -rf /var/lib/apt/lists/* /tmp/*.deb

RUN curl -fsSLo /tmp/gitleaks.tgz "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" \
 && echo "${GITLEAKS_SHA256}  /tmp/gitleaks.tgz" | sha256sum -c - \
 && tar -C /usr/local/bin --no-same-owner -xzf /tmp/gitleaks.tgz gitleaks \
 && rm /tmp/gitleaks.tgz

# uid 1000 は ubuntu ユーザーが使っているので入れ替える。ホームは PVC で上書きされる。
# ホスト鍵は公開イメージに残さない（初回起動時に PVC に作る）。
# コンテナでは pam_loginuid が CAP_AUDIT_CONTROL なしで失敗するので optional にする。
RUN userdel -r ubuntu \
 && useradd -m -u 1000 -U -s /bin/bash "${DEV_USER}" \
 && echo "${DEV_USER} ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/${DEV_USER}" \
 && chmod 0440 "/etc/sudoers.d/${DEV_USER}" \
 && rm -f /etc/ssh/ssh_host_* \
 && sed -i 's/^session\s\+required\s\+pam_loginuid.so/session optional pam_loginuid.so/' /etc/pam.d/sshd

COPY sshd_config /etc/ssh/sshd_config.d/devbox.conf
COPY environment /etc/environment
COPY profile.sh /etc/profile.d/devbox.sh
COPY tmux.conf /etc/skel/.tmux.conf
# パッケージの既定の設定を置き換える（`sudo supervisorctl` が -c なしで使える）。
COPY supervisord.conf /etc/supervisor/supervisord.conf
COPY hermes-managed.yaml /etc/hermes/config.yaml
COPY --chmod=0755 bin/ /usr/local/bin/

# コンテナの PATH にはホームを入れない。root で動くもの（supervisord、起動スクリプト、probe、kubectl exec）が
# ホームに置かれたプログラムを実行しないため（code-server の端末や Hermes は sudo できないが、ホームには書ける）。
# youkan の PATH などは /etc/environment に書く。SSH では pam_env が、code-server と Hermes の gateway では
# 起動スクリプトが読み込む。
ENV PATH=/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["supervisord", "-c", "/etc/supervisor/supervisord.conf"]
