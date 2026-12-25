# ログインシェルでも /etc/environment と同じ PATH を保つ（ssh の非対話コマンドは pam_env が渡す）。
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) PATH="$HOME/.local/bin:$HOME/go/bin:/usr/local/go/bin:$PATH" ;;
esac
export PATH
export NPM_CONFIG_PREFIX="$HOME/.local"
