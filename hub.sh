#!/usr/bin/env bash
# Launch the Command Center from a desktop icon. This is what the dock runs.
#
# THE MODEL: the server is the instrument, the window is a view of it.
#
# `hub.py` owns the BLE link and holds a recording in memory until the run ends
# (experiments.Recorder.save writes at stop, not as it goes). So closing the
# window must not stop the server: an accidental click on the X would drop the
# link and lose an in-flight capture with nothing on disk to show for it.
#
#   click the icon   -> server if none is up, then a window onto it
#   click it again   -> another window onto the SAME server, never a second one
#   close the window -> nothing happens to the server or the device
#   "Release device" -> stops the server, and refuses while a run is going
#   click during the Command Center's own update -> no server is started: the
#                       updater starts one when it is done, and the window
#                       opens onto that one
#
# A dock click has NO terminal attached, so anything printed on the way to
# dying goes nowhere and the icon just bounces. Everything here is teed to a
# log, and a failure is shown in a dialog with the end of the log below it,
# or, where only a notification can be shown, in a notification that names
# the log's file. Where neither can be shown, it is in the log alone.
#
# IT ALSO CHOOSES THE INTERPRETER, and does not trust PATH to do it. A desktop
# session's PATH is not the shell's: a terminal may resolve `python3` to an
# environment that has bleak while the dock resolves it to /usr/bin/python3,
# which may not. Trusting PATH would let the icon and the terminal run
# different programs.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# hub.py serves on 8080. COMMAND_CENTER_PORT exists for the tests, whose
# stand-in for hub.py serves elsewhere, and is set by nothing else.
PORT="${COMMAND_CENTER_PORT:-8080}"
URL="http://127.0.0.1:$PORT"
LOG="${XDG_CACHE_HOME:-$HOME/.cache}/command-center.log"
PIDFILE="${XDG_RUNTIME_DIR:-/tmp}/command-center.pid"
mkdir -p "$(dirname "$LOG")"

say() { echo "$*" >>"$LOG"; }
say "=== $(date -Is)  hub.sh $* from $HERE"

# Errors have to reach a screen, because there is no terminal behind the icon.
# A dialog shows the end of the log below what went wrong, and $2, when
# given, is a sentence that points to it, said in the dialog alone: a
# notification shows nothing below its text, and names the log's file.
fail() {
  say "FAILED: $1"
  if command -v zenity >/dev/null 2>&1; then
    zenity --error --no-wrap --title="Command Center" \
      --text="$(printf '%s' "$1${2:+ $2}" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g')

$(printf '%s' "$(tail -n 15 "$LOG")" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g')" 2>/dev/null
  elif command -v notify-send >/dev/null 2>&1; then
    notify-send -u critical "Command Center" "$1 — see $LOG"
  fi
  exit 1
}

# The page serves with or without a device, so a live server answering /api/status
# is the whole readiness test. Two seconds is generous for a loopback request.
status_json() { curl -fsS --max-time 2 "$URL/api/status" 2>/dev/null; }
hub_up() { status_json >/dev/null; }

# ---------------------------------------------------------------------------
# Release device: stop the server, but never mid-run.
#
# `running` is the name of the experiment in flight, or null. Refusing here is
# the point of the action: the samples for that run are in the server's memory
# and nowhere else, so killing it discards them silently.
if [ "${1:-}" = "--quit" ]; then
  js="$(status_json)" || { say "nothing serving on $PORT"; exit 0; }
  run="$(printf '%s' "$js" | python3 -c \
        'import json,sys; print(json.load(sys.stdin).get("running") or "")' 2>/dev/null)"
  if [ -n "$run" ]; then
    say "refused: '$run' is running"
    zenity --warning --no-wrap --title="Command Center" \
      --text="<b>$run</b> is recording.\n\nThe samples for this run are in memory and are only written to\ndisk when the run ends. Stop it from the page first." 2>/dev/null \
      || notify-send -u critical "Command Center" "$run is recording — stop it from the page first" 2>/dev/null
    exit 1
  fi
  pid=""
  [ -r "$PIDFILE" ] && pid="$(cat "$PIDFILE" 2>/dev/null)"
  [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null || pid="$(pgrep -f "[h]ub\.py" | head -1)"
  if [ -n "$pid" ]; then
    say "stopping hub pid $pid"
    kill "$pid" 2>/dev/null
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      kill -0 "$pid" 2>/dev/null || break
      sleep 0.3
    done
    kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
    rm -f "$PIDFILE"
    command -v notify-send >/dev/null 2>&1 &&
      notify-send "Command Center" "Server stopped, device released" 2>/dev/null
  else
    say "serving, but no pid found — leaving it alone"
  fi
  exit 0
fi

# ---------------------------------------------------------------------------
# The Command Center's own update.
#
# While update.py changes this folder it holds the file .update-under-way here
# locked, and the lock goes with its process however that ends. It starts the
# server itself when it is done, the new one, or the one that ran before when
# the update failed, so a click meanwhile starts none: it waits for that
# server, up to UPDATE_WAIT_S, and opens a window onto it like one already
# running. A mark nothing holds was left by an updater that is no longer
# running, counts as gone, and hub.py removes it as it starts.
#
# The lock is tested with flock(1), which takes the same lock update.py takes,
# or else with the python3 on PATH, as --quit reads the status. Neither is the
# interpreter chosen below: that choice needs the library, which the update
# may be installing.
MARK="$HERE/.update-under-way"
UPDATE_WAIT_S=300
# What hub.py says when it is started during an update, word for word as
# tests/program-update-words.json holds it.
UNDER_WAY="The Command Center is being updated. It starts by itself when the update is done."
update_under_way() {
  [ -e "$MARK" ] || return 1
  if command -v flock >/dev/null 2>&1; then
    ! flock -n "$MARK" true 2>/dev/null
  elif command -v python3 >/dev/null 2>&1; then
    ! python3 -c '
import fcntl, os, sys
fcntl.flock(os.open(sys.argv[1], os.O_RDONLY), fcntl.LOCK_EX | fcntl.LOCK_NB)
' "$MARK" 2>/dev/null
  else
    return 1
  fi
}

# ---------------------------------------------------------------------------
# Start the server, unless one is already serving.
#
# hub.py binds 127.0.0.1:8080 unconditionally, so a second instance dies on
# "address in use". That is exactly what a second dock click would do, which is
# why this checks first and opens another window onto the running one instead.
if hub_up; then
  say "hub already serving on $PORT"
elif update_under_way; then
  say "    $UNDER_WAY"
  until hub_up; do
    [ "$SECONDS" -lt "$UPDATE_WAIT_S" ] || fail "The server did not come up on $URL within $UPDATE_WAIT_S s."
    sleep 0.5
  done
  say "    the server is up"
else
  # What the server cannot start without. Probed with
  # importlib.util.find_spec, which LOCATES a module without executing it:
  # importing numpy for real, once per candidate, would add seconds to a launch.
  # pyserial and scipy are optional and deliberately not required here.
  # `intomind` is the IntoMind library, which is installed rather than found on
  # a relative path.
  # An interpreter that has aiohttp but not intomind fails this probe with a
  # dialog naming the missing package, rather than an ImportError with no
  # terminal attached.
  #
  # An interpreter that has them all is then asked the version of its
  # intomind library, which it imports for that, and the version is judged by
  # the program's own rule, library_too_old in hub.py, read out of hub.py
  # itself, so the launcher never starts the program on a library the
  # program refuses. Modules are looked for where the program looks for
  # them, its own folder first.
  REQUIRED="aiohttp bleak numpy intomind"

  # $1 = interpreter. Prints, separated by tabs, "missing" and the modules it
  # is missing; or "old", the library the program needs, what this one has,
  # and the program's sentence; or nothing when it has everything. One that
  # cannot run the probe to its end prints nothing either, and the program
  # it starts says what is wrong in the log, which the dialog shows.
  probe() {
    "$1" -c '
import ast, importlib.util, re, sys
here = sys.argv[1]
sys.path[0] = here
missing = [m for m in sys.argv[2:] if importlib.util.find_spec(m) is None]
if missing:
    print("missing", " ".join(missing), sep="\t")
    sys.exit()
path = here + "/hub.py"
with open(path, encoding="utf-8") as f:
    tree = ast.parse(f.read(), path)
rule = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "library_too_old"
        or isinstance(n, ast.Assign) and {getattr(t, "id", None) for t in n.targets} & {"LIBRARY_NEEDED", "_PRE_RELEASE"}]
found = {"re": re}
exec(compile(ast.Module(rule, []), path, "exec"), found)
import intomind
version = getattr(intomind, "__version__", None)
said = found["library_too_old"](version)
if said:
    has = f"intomind {version}" if version else "an intomind library that states no version"
    print("old", found["LIBRARY_NEEDED"], has, said, sep="\t")
' "$HERE" $REQUIRED 2>/dev/null
  }

  # In order, so an explicit answer always beats a guess. Environments are
  # globbed rather than named: naming one breaks the day it is rebuilt.
  CANDIDATES=()
  [ -n "${COMMAND_CENTER_PYTHON:-}" ] && CANDIDATES+=("$COMMAND_CENTER_PYTHON")
  [ -n "${CONDA_PREFIX:-}" ] && CANDIDATES+=("$CONDA_PREFIX/bin/python3")
  CANDIDATES+=("$(command -v python3 2>/dev/null || true)")
  for d in "$HOME"/miniconda3/envs/*/bin/python3 "$HOME"/anaconda3/envs/*/bin/python3 \
           "$HOME"/.venv/bin/python3 "$HERE"/.venv/bin/python3 /usr/bin/python3; do
    [ -x "$d" ] && CANDIDATES+=("$d")
  done

  # The first that has every module and a library new enough. Where some have
  # every module and none a library new enough, the program's own sentence
  # is said, of the first of them.
  PY=""; REPORT=""; OLD=""; NEEDED=""
  for c in "${CANDIDATES[@]}"; do
    [ -n "$c" ] && [ -x "$c" ] || continue
    IFS=$'\t' read -r kind first has said <<<"$(probe "$c")"
    case "$kind" in
      missing) REPORT="$REPORT
  $c — missing: $first" ;;
      old) [ -n "$OLD" ] || { OLD="$said"; NEEDED="$first"; }
           REPORT="$REPORT
  $c — $has" ;;
      *) PY="$c"; break ;;
    esac
  done
  [ -n "$PY" ] || [ -z "$OLD" ] || fail "$OLD
Tried:$REPORT

Install the intomind library $NEEDED or later, or set COMMAND_CENTER_PYTHON to an interpreter that has it."
  [ -n "$PY" ] || fail "No Python has everything the Command Center needs ($REQUIRED).
Tried:$REPORT

Install the missing package, or set COMMAND_CENTER_PYTHON to an interpreter that has them."

  say "    interpreter: $PY"
  # setsid so the server outlives this script, this terminal and the window.
  # The link to a device someone may be wearing is not something a closing
  # window gets to drop.
  setsid nohup "$PY" "$HERE/hub.py" >>"$LOG" 2>&1 &
  echo $! >"$PIDFILE"
  say "    started pid $(cat "$PIDFILE")"

  # It binds the port before it goes looking for a device, so this waits on the
  # port and not on the BLE scan. 15 s covers an import of numpy on a cold page
  # cache; past that something is actually wrong.
  ready=""
  for _ in $(seq 1 75); do
    if hub_up; then ready=1; break; fi
    kill -0 "$(cat "$PIDFILE")" 2>/dev/null || break
    sleep 0.2
  done
  if [ -z "$ready" ]; then
    if kill -0 "$(cat "$PIDFILE")" 2>/dev/null; then
      fail "The server did not come up on $URL within 15 s."
    fi
    fail "The server stopped as it started." "What it said is below."
  fi
fi

# ---------------------------------------------------------------------------
# The window.
#
# Chrome's --app gives a window with no tab strip and no address bar, which is
# what makes it read as an application rather than a browser. --class sets the
# window's identity so the shell groups it under this icon instead of under
# Chrome. Falling back to the default browser costs a tab strip, not the app.
open_window() {
  for c in google-chrome chromium chromium-browser brave-browser microsoft-edge; do
    if command -v "$c" >/dev/null 2>&1; then
      say "    window: $c --app"
      setsid nohup "$c" --app="$URL" --class=command-center --name=command-center \
        >>"$LOG" 2>&1 &
      return 0
    fi
  done
  say "    window: xdg-open (no Chromium-family browser found)"
  setsid nohup xdg-open "$URL" >>"$LOG" 2>&1 &
}
open_window
exit 0
