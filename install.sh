#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
target_dir="${HOME}/.local/bin"
names=(ide-tmux)
[[ $# -le 1 ]] || { echo 'Usage: install.sh [--agent-ssh | --codex-ide-bridge]' >&2; exit 2; }
case "${1:-}" in
  "") ;;
  --agent-ssh) names+=(agent-ssh) ;;
  --codex-ide-bridge)
    /usr/bin/python3 -I -c 'import wsproto' ||
      { echo 'The Codex bridge requires the system python3-wsproto package.' >&2; exit 1; }
    names=(codex-ide-bridge)
    ;;
  *) echo 'Usage: install.sh [--agent-ssh | --codex-ide-bridge]' >&2; exit 2 ;;
esac
if [[ "${names[0]}" != codex-ide-bridge ]]; then
  command -v tmux >/dev/null || { echo 'Install tmux first; see README.md.' >&2; exit 1; }
fi
if [[ "${1:-}" == --agent-ssh ]]; then
  command -v systemd-run >/dev/null || { echo 'agent-ssh requires a systemd user manager.' >&2; exit 1; }
fi
mkdir -p -- "$target_dir"
for name in "${names[@]}"; do
  target="$target_dir/$name"
  if [[ -e "$target" || -L "$target" ]]; then
    [[ -L "$target" && "$(readlink -- "$target")" == "$project_dir/bin/$name" ]] || {
      echo "Refusing to overwrite existing $target" >&2; exit 1;
    }
  else
    ln -s -- "$project_dir/bin/$name" "$target"
  fi
done
if [[ "${names[0]}" == codex-ide-bridge ]]; then
  printf 'Codex IDE bridge: %s\n' "$target_dir/codex-ide-bridge"
  exit 0
fi
printf 'Classic tmux: %s attach work\n' "$target_dir/ide-tmux"
if [[ ${1:-} == --agent-ssh ]]; then
  printf 'Bounded agent terminal: %s work\n' "$target_dir/agent-ssh"
fi
