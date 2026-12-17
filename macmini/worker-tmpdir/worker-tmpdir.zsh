# Sourced by ~/.zshenv to isolate Herdr worker TMPDIR/TMP/TEMP onto the SSD.
# Fail-closed on every unexpected condition: falls back silently to existing TMPDIR.
() {
  emulate -L zsh
  setopt local_options no_err_exit no_xtrace no_verbose

  local _raw="${HERDR_BROWSER_TASK:-}"
  [[ -n "$_raw" ]] || return 0
  [[ "$_raw" != *$'\n'* && "$_raw" != *$'\r'* ]] || return 0

  local _slug="${_raw%%#*}"
  local _ticket="${_raw#*#}"
  [[ "$_raw" == "${_slug}#${_ticket}" ]] || return 0
  [[ -n "$_slug" && -n "$_ticket" ]] || return 0

  # Allowlist characters strictly to prevent traversal, injection, or shell metacharacters.
  [[ "$_slug" != *[^A-Za-z0-9._-]* ]] || return 0
  [[ "$_ticket" != *[^0-9]* ]] || return 0
  [[ "$_slug" != *..* && "$_slug" != .* && "$_slug" != -* ]] || return 0

  local _repo=""
  case "$_slug" in
    Volumes-JCV-Projects-app-*)
      _repo="${_slug#Volumes-JCV-Projects-app-}"
      ;;
    Volumes-JCV-Projects-*)
      _repo="${_slug#Volumes-JCV-Projects-}"
      ;;
    *)
      _repo="$_slug"
      ;;
  esac

  [[ -n "$_repo" && "$_repo" != *..* && "$_repo" != .* && "$_repo" != -* && "$_repo" != *[^A-Za-z0-9._-]* ]] || return 0

  # Keep full /Volumes/JCV-Projects/cache/tmp/<dir_name>/ <= 60 bytes (macOS AF_UNIX limit ~104).
  # Base "/Volumes/JCV-Projects/cache/tmp" (31) + "/" (1) + "/" (1) = 33 => max name = 27.
  integer _max_name=27
  local _candidate="${_repo}-${_ticket}"
  local _dir_name=""

  # Reserve all hash-shaped suffixes, including t-<all numeric hash>.
  # Only canonical lowercase app tasks keep the plain legacy spelling.
  setopt extended_glob
  if (( ${#_candidate} <= _max_name )) &&
     [[ "$_slug" == Volumes-JCV-Projects-app-* && "$_repo" != *[A-Z]* &&
        "$_repo" != *-[0-9a-f](#c8) && "$_candidate" != t-[0-9a-f](#c8) ]]; then
    _dir_name="$_candidate"
  else
    local _ch _hash
    integer _i _code _h=2166136261
    for (( _i = 1; _i <= ${#_raw}; _i++ )); do
      _ch="${_raw[_i]}"
      _code=$(( #_ch ))
      _h=$(( ((_h ^ _code) * 16777619) & 0xffffffff ))
    done
    _h=$(( (_h ^ (_h >> 16)) & 0xffffffff ))
    _h=$(( (_h * 0x85ebca6b) & 0xffffffff ))
    _h=$(( (_h ^ (_h >> 13)) & 0xffffffff ))
    _h=$(( (_h * 0xc2b2ae35) & 0xffffffff ))
    _h=$(( (_h ^ (_h >> 16)) & 0xffffffff ))
    printf -v _hash '%08x' "$_h"

    integer _keep=$(( _max_name - 8 - ${#_ticket} - 2 ))
    if (( _keep >= 1 )); then
      local _prefix="${_repo[1,_keep]}"
      while [[ -n "$_prefix" && ( "$_prefix" == *. || "$_prefix" == *- ) ]]; do
        _prefix="${_prefix%?}"
      done
      if [[ -n "$_prefix" ]]; then
        _dir_name="${_prefix}-${_hash}-${_ticket}"
      else
        _dir_name="w-${_hash}-${_ticket}"
      fi
      if (( ${#_dir_name} > _max_name )); then
        _dir_name="t-${_hash}"
      fi
    else
      _dir_name="t-${_hash}"
    fi
  fi

  [[ -n "$_dir_name" ]] || return 0
  (( ${#_dir_name} <= _max_name )) || return 0
  [[ "$_dir_name" != *..* && "$_dir_name" != .* && "$_dir_name" != -* && "$_dir_name" != *[^A-Za-z0-9._-]* ]] || return 0

  local _default_ssd="/Volumes/JCV-Projects"
  local _ssd_root="${JCV_WORKER_TMPDIR_SSD_ROOT:-$_default_ssd}"
  while [[ "$_ssd_root" != "/" && "$_ssd_root" == */ ]]; do
    _ssd_root="${_ssd_root%/}"
  done
  [[ "$_ssd_root" == /* && "$_ssd_root" != "/" && "$_ssd_root" != *..* ]] || return 0

  integer _is_test_ssd=0
  [[ "$_ssd_root" != "$_default_ssd" ]] && _is_test_ssd=1

  # Load only b:zstat so /usr/bin/stat is never shadowed.
  zmodload -F zsh/stat b:zstat 2>/dev/null || return 0
  integer _has_zf=0
  zmodload -F zsh/files b:zf_mkdir b:zf_chmod 2>/dev/null && _has_zf=1

  typeset -A _st_ssd _st_parent _st_cache _st_tmp _st_tgt
  zstat -L -H _st_ssd -- "$_ssd_root" 2>/dev/null || return 0
  # Must be a real directory (not a symlink) on a separate filesystem from its parent.
  (( (_st_ssd[mode] & 8#170000) == 8#040000 )) || return 0

  local _parent_dev=""
  if (( _is_test_ssd )) && [[ -n "${JCV_WORKER_TMPDIR_FAKE_PARENT_DEV:-}" ]]; then
    _parent_dev="$JCV_WORKER_TMPDIR_FAKE_PARENT_DEV"
  else
    zstat -L -H _st_parent -- "${_ssd_root:h}" 2>/dev/null || return 0
    _parent_dev="${_st_parent[device]}"
  fi
  [[ "${_st_ssd[device]}" != "$_parent_dev" ]] || return 0

  if (( ! _is_test_ssd )); then
    (( ${#_ssd_root} + 11 + ${#_dir_name} + 1 <= 60 )) || return 0
  fi

  local _ssd_dev="${_st_ssd[device]}"
  local _expected_uid="$EUID"
  if (( _is_test_ssd )) && [[ -n "${JCV_WORKER_TMPDIR_FAKE_EUID:-}" ]]; then
    _expected_uid="$JCV_WORKER_TMPDIR_FAKE_EUID"
  fi

  local _cache_dir="${_ssd_root}/cache"
  if ! zstat -L -H _st_cache -- "$_cache_dir" 2>/dev/null; then
    if (( _has_zf )); then
      zf_mkdir -- "$_cache_dir" 2>/dev/null
    else
      /bin/mkdir -- "$_cache_dir" 2>/dev/null
    fi
    zstat -L -H _st_cache -- "$_cache_dir" 2>/dev/null || return 0
  fi
  (( (_st_cache[mode] & 8#170000) == 8#040000 )) || return 0
  [[ "${_st_cache[device]}" == "$_ssd_dev" ]] || return 0
  (( _st_cache[uid] == EUID )) || return 0
  [[ -x "$_cache_dir" ]] || return 0

  local _tmp_root="${_cache_dir}/tmp"
  if ! zstat -L -H _st_tmp -- "$_tmp_root" 2>/dev/null; then
    if (( _has_zf )); then
      zf_mkdir -m 0700 -- "$_tmp_root" 2>/dev/null
    else
      /bin/mkdir -m 0700 -- "$_tmp_root" 2>/dev/null
    fi
    zstat -L -H _st_tmp -- "$_tmp_root" 2>/dev/null || return 0
  fi
  (( (_st_tmp[mode] & 8#170000) == 8#040000 )) || return 0
  [[ "${_st_tmp[device]}" == "$_ssd_dev" ]] || return 0
  (( _st_tmp[uid] == EUID )) || return 0
  (( (_st_tmp[mode] & 8#0700) == 8#0700 )) || return 0
  [[ -r "$_tmp_root" && -w "$_tmp_root" && -x "$_tmp_root" ]] || return 0
  if (( (_st_tmp[mode] & 8#7777) != 8#0700 )); then
    if (( _has_zf )); then
      zf_chmod 0700 "$_tmp_root" 2>/dev/null || return 0
    else
      /bin/chmod 0700 -- "$_tmp_root" 2>/dev/null || return 0
    fi
    zstat -L -H _st_tmp -- "$_tmp_root" 2>/dev/null || return 0
    (( (_st_tmp[mode] & 8#170000) == 8#040000 )) || return 0
    [[ "${_st_tmp[device]}" == "$_ssd_dev" ]] || return 0
    (( _st_tmp[uid] == EUID )) || return 0
    (( (_st_tmp[mode] & 8#7777) == 8#0700 )) || return 0
  fi

  local _target_dir="${_tmp_root}/${_dir_name}"
  if ! zstat -L -H _st_tgt -- "$_target_dir" 2>/dev/null; then
    if (( _has_zf )); then
      zf_mkdir -m 0700 -- "$_target_dir" 2>/dev/null
    else
      /bin/mkdir -m 0700 -- "$_target_dir" 2>/dev/null
    fi
    zstat -L -H _st_tgt -- "$_target_dir" 2>/dev/null || return 0
  fi

  (( (_st_tgt[mode] & 8#170000) == 8#040000 )) || return 0
  [[ "${_st_tgt[device]}" == "$_ssd_dev" ]] || return 0
  (( _st_tgt[uid] == _expected_uid )) || return 0
  (( (_st_tgt[mode] & 8#0700) == 8#0700 )) || return 0
  [[ -r "$_target_dir" && -w "$_target_dir" && -x "$_target_dir" ]] || return 0

  if (( (_st_tgt[mode] & 8#7777) != 8#0700 )); then
    if (( _has_zf )); then
      zf_chmod 0700 "$_target_dir" 2>/dev/null || return 0
    else
      /bin/chmod 0700 -- "$_target_dir" 2>/dev/null || return 0
    fi
    zstat -L -H _st_tgt -- "$_target_dir" 2>/dev/null || return 0
    (( (_st_tgt[mode] & 8#170000) == 8#040000 )) || return 0
    [[ "${_st_tgt[device]}" == "$_ssd_dev" ]] || return 0
    (( _st_tgt[uid] == _expected_uid )) || return 0
    (( (_st_tgt[mode] & 8#7777) == 8#0700 )) || return 0
  fi

  # Claim a new or legacy directory once. A racing claimant may win;
  # only an exact, complete binding permits use, even on hash collisions.
  local _marker="${_target_dir}/.herdr-task"
  typeset -A _st_key
  if ! zstat -L -H _st_key -- "$_marker" 2>/dev/null; then
    zmodload -F zsh/system b:sysopen 2>/dev/null || return 0
    local _fd
    if sysopen -w -o creat,excl -m 0600 -u _fd -- "$_marker" 2>/dev/null; then
      print -rn -u "$_fd" -- "$_raw" 2>/dev/null
      exec {_fd}>&-
    fi
    zstat -L -H _st_key -- "$_marker" 2>/dev/null || return 0
  fi
  (( (_st_key[mode] & 8#170000) == 8#100000 && _st_key[size] == ${#_raw} )) || return 0
  [[ -r "$_marker" && "$(<"$_marker")" == "$_raw" ]] || return 0

  export TMPDIR="${_target_dir}/"
  export TMP="${_target_dir}/"
  export TEMP="${_target_dir}/"
  return 0
}
