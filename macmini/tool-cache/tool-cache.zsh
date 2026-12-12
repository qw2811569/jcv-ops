# Sourced by ~/.zshenv. Keep this path quiet and avoid forking on normal startup.
() {
  emulate -L zsh
  setopt local_options no_err_exit no_xtrace no_verbose

  local default_ssd=/Volumes/JCV-Projects
  local ssd=${JCV_TOOL_CACHE_SSD_ROOT:-$default_ssd}
  [[ $ssd == /* ]] || return 0
  ssd=${ssd:a}
  [[ $ssd != / ]] || return 0

  zmodload -F zsh/stat b:zstat || return 0
  local -A volume parent directory
  zstat -L -H volume -- "$ssd" || return 0
  zstat -L -H parent -- "${ssd:h}" || return 0
  (( (volume[mode] & 8#170000) == 8#040000 &&
     (parent[mode] & 8#170000) == 8#040000 )) || return 0

  local parent_device=$parent[device] owner=$EUID
  # These test overrides only take effect for an alternate mount point.
  if [[ $ssd != $default_ssd && ${ssd:A} != $default_ssd ]]; then
    parent_device=${JCV_TOOL_CACHE_FAKE_PARENT_DEV:-$parent_device}
    owner=${JCV_TOOL_CACHE_FAKE_EUID:-$owner}
  fi
  [[ $volume[device] != $parent_device ]] || return 0

  local cache=$ssd/cache root=$ssd/cache/tool
  local dir name entry
  integer readonly_check=0
  [[ ${JCV_TOOL_CACHE_READONLY_CHECK:-} == 1 ]] && readonly_check=1
  local -a mkdir_cmd=(/bin/mkdir)
  zmodload -F zsh/files b:zf_mkdir && mkdir_cmd=(builtin zf_mkdir)

  # No recursive mkdir. The mount point must already exist on another device.
  for dir in "$cache" "$root"; do
    if ! zstat -L -H directory -- "$dir"; then
      (( ! readonly_check )) || return 0
      zstat -L -H parent -- "${dir:h}" || return 0
      [[ $parent[device] == $volume[device] ]] || return 0
      "${mkdir_cmd[@]}" -m 0700 -- "$dir"
      zstat -L -H directory -- "$dir" || return 0
    fi
    (( (directory[mode] & 8#170000) == 8#040000 )) || return 0
    [[ $directory[device] == $volume[device] && $directory[uid] == $EUID &&
       -r $dir && -w $dir && -x $dir ]] || return 0
  done
  [[ $directory[uid] == $owner ]] || return 0
  (( (directory[mode] & 8#7777) == 8#0700 )) || return 0

  local -a targets=(
    XDG_CACHE_HOME:xdg
    npm_config_cache:npm
    npm_config_devdir:node-gyp
    PIP_CACHE_DIR:pip
    UV_CACHE_DIR:uv
    BUN_INSTALL_CACHE_DIR:bun
    HOMEBREW_CACHE:homebrew
    COREPACK_HOME:corepack
    YARN_CACHE_FOLDER:yarn
    npm_config_store_dir:pnpm-store
    PUPPETEER_CACHE_DIR:puppeteer
    HF_HUB_CACHE:huggingface-hub
    GOCACHE:go-build
    PLAYWRIGHT_BROWSERS_PATH:ms-playwright
  )
  for entry in "${targets[@]}"; do
    name=${entry%%:*}
    (( ${(P)+name} )) && continue
    dir=$root/${entry#*:}
    [[ $name == PLAYWRIGHT_BROWSERS_PATH ]] && dir=$cache/ms-playwright

    if ! zstat -L -H directory -- "$dir"; then
      (( ! readonly_check )) || continue
      zstat -L -H parent -- "${dir:h}" || continue
      [[ $parent[device] == $volume[device] ]] || continue
      "${mkdir_cmd[@]}" -m 0700 -- "$dir"
      zstat -L -H directory -- "$dir" || continue
    fi
    (( (directory[mode] & 8#170000) == 8#040000 )) || continue
    [[ $directory[device] == $volume[device] && $directory[uid] == $EUID &&
       -r $dir && -w $dir && -x $dir ]] || continue
    # Keep the existing Playwright directory and its mode.
    if [[ $name != PLAYWRIGHT_BROWSERS_PATH ]]; then
      (( (directory[mode] & 8#7777) == 8#0700 )) || continue
    fi
    typeset -gx "${name}=${dir}"
  done
  return 0
} >/dev/null 2>&1
