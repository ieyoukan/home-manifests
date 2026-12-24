# ログインシェルでも /etc/environment と同じ PATH を保つ（ssh の非対話コマンドは pam_env が渡す）。
case ":$PATH:" in
  *":/usr/local/go/bin:"*) ;;
  *) PATH="$HOME/.local/bin:$HOME/go/bin:/usr/local/go/bin:$PATH" ;;
esac
export PATH
export NPM_CONFIG_PREFIX="$HOME/.local"
# tmux のソケットは Pod 内の共有ディレクトリに置く。SSH で始めたセッションに code-server の端末からも入れる。
export TMUX_TMPDIR=/run/devbox
