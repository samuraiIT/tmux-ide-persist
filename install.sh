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
    command -v systemctl >/dev/null || { echo 'The Codex bridge requires a systemd user manager.' >&2; exit 1; }
    systemctl --user show-environment >/dev/null ||
      { echo 'The systemd user manager is not reachable; use a login session or loginctl enable-linger.' >&2; exit 1; }
    mkdir -p -- "$target_dir"
    unit=samurai-codex-ide.service
    unit_dir="$HOME/.config/systemd/user"
    mkdir -p -- "$unit_dir"
    target="$target_dir/codex-ide-shared"
    source="$project_dir/bin/codex-ide-bridge"
    releases="$HOME/.local/share/codex-ide-bridge/releases/"
    # Plan first: replace only links that already point to this project or to an
    # installed release, and refuse drop-ins before anything changes.
    plan() {
      local link=$1 kind=$2 have
      if [[ -L "$link" ]]; then
        have="$(readlink -- "$link")"
        [[ "$have" == "$releases"* || "$have" == "$project_dir/"* ]] ||
          { echo "Unexpected $kind link $link -> $have" >&2; exit 1; }
        printf '%s' "$have"
      elif [[ -e "$link" ]]; then
        echo "Unexpected $kind file at $link" >&2; exit 1
      fi
    }
    old_bridge="$(plan "$target" bridge)"
    old_unit="$(plan "$unit_dir/$unit" unit)"
    if [[ -z "$old_unit" ]]; then
      [[ "$(systemctl --user show "$unit" -p LoadState --value)" == not-found ]] ||
        { echo "Existing user unit $unit outside this installer" >&2; exit 1; }
    fi
    [[ "$(systemctl --user show "$unit" -p DropInPaths --value)" == "" ]] ||
      { echo "Drop-ins override $unit; review them first" >&2; exit 1; }
    swap() {  # swap LINK TARGET-or-empty
      if [[ -n "$2" ]]; then
        ln -sfn -- "$2" "$1.new.$$" && mv -T -- "$1.new.$$" "$1"
      else
        rm -f -- "$1"
      fi
    }
    undo() {
      echo "Install check failed: $1. Restoring previous links." >&2
      swap "$unit_dir/$unit" "$old_unit"
      swap "$target" "$old_bridge"
      systemctl --user daemon-reload
      exit 1
    }
    swap "$unit_dir/$unit" "$project_dir/config/$unit"
    swap "$target" "$source"
    systemctl --user daemon-reload || undo "daemon-reload"
    [[ "$(systemctl --user show "$unit" -p LoadState --value)" == loaded ]] || undo "unit not loaded"
    [[ "$(systemctl --user show "$unit" -p DropInPaths --value)" == "" ]] || undo "drop-ins appeared"
    [[ "$(systemctl --user show "$unit" -p FragmentPath --value)" -ef "$project_dir/config/$unit" ]] ||
      undo "unit fragment path"
    printf 'Unit link: %s -> %s\nBridge link: %s -> %s\n' "${old_unit:-none}" "$project_dir/config/$unit" \
      "${old_bridge:-none}" "$source"
    printf 'Bridge ready at %s. Next: %s apply; a running unit keeps its old binary until an idle restart.\n' "$target" "$project_dir/bin/codex-ide-receiver"
    legacy="$target_dir/codex-ide-bridge"
    if [[ -L "$legacy" ]]; then
      printf 'Version 1.1 link %s -> %s is still present: clear chatgpt.cliExecutable, then remove it.\n' \
        "$legacy" "$(readlink -- "$legacy")" >&2
    fi
    exit 0
    ;;
  *) echo 'Usage: install.sh [--agent-ssh | --codex-ide-bridge]' >&2; exit 2 ;;
esac
command -v tmux >/dev/null || { echo 'Install tmux first; see README.md.' >&2; exit 1; }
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
printf 'Classic tmux: %s attach work\n' "$target_dir/ide-tmux"
if [[ ${1:-} == --agent-ssh ]]; then
  printf 'Bounded agent terminal: %s work\n' "$target_dir/agent-ssh"
fi
