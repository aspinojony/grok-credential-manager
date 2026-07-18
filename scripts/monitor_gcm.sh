#!/usr/bin/env bash
# GCM watchdog — quiet mode: only prints ALERT / RECOVERED / important EVENT / STATUS changes.
set +e
BASE="${GCM_BASE:-http://127.0.0.1:8787}"
ERR="${GCM_ERR:-/Users/a0000/Projects/cpa-manager/data/cpa-manager.stderr.log}"
INTERVAL="${GCM_INTERVAL:-60}"
last_event_id=0
fail_count=0
stderr_offset=0
last_status_sig=""
heartbeat_every="${GCM_HEARTBEAT_EVERY:-30}"  # print OK heartbeat every N loops (~30 min if interval=60)
loop_n=0

last_event_id=$(curl -sS --max-time 5 "$BASE/api/events?limit=1" 2>/dev/null | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
    items = d.get("items") or []
    print(items[0]["id"] if items else 0)
except Exception:
    print(0)
' 2>/dev/null || echo 0)

if [[ -f "$ERR" ]]; then
  stderr_offset=$(wc -c < "$ERR" | tr -d ' ')
fi

echo "MONITOR_START quiet=1 base=$BASE last_event_id=$last_event_id interval=${INTERVAL}s heartbeat_every=${heartbeat_every} pid=$$ $(date -u +%Y-%m-%dT%H:%M:%SZ)"

while true; do
  ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  loop_n=$((loop_n + 1))

  health=$(curl -sS --max-time 5 -o /dev/null -w "%{http_code}" "$BASE/api/health" 2>/dev/null || echo "000")
  if [[ "$health" != "200" ]]; then
    fail_count=$((fail_count + 1))
    echo "ALERT health_http=$health fail_count=$fail_count at=$ts"
  else
    if [[ "$fail_count" -gt 0 ]]; then
      echo "RECOVERED health_ok after fail_count=$fail_count at=$ts"
    fi
    fail_count=0
  fi

  # overview: only emit STATUS when signature changes; always ALERT on dead/remote_err
  status_out=$(curl -sS --max-time 8 "$BASE/api/overview" 2>/dev/null | python3 -c '
import sys, json
try:
    d = json.load(sys.stdin)
except Exception as e:
    print("ALERT overview_parse_fail {}".format(e))
    raise SystemExit(0)
loc = d.get("local") or {}
site = d.get("active_site") or {}
sig = "t={}|a={}|d={}|r={}|e={}|s={}|w={}|m={}".format(
    loc.get("total"),
    loc.get("active"),
    loc.get("dead"),
    d.get("remote_files"),
    d.get("remote_error"),
    site.get("name"),
    d.get("workers"),
    d.get("auto_remint"),
)
print("SIG {}".format(sig))
print(
    "STATUS total={total} active={active} dead={dead} remote={remote} remote_err={remote_err} site={site} workers={workers} remint={remint}".format(
        total=loc.get("total"),
        active=loc.get("active"),
        dead=loc.get("dead"),
        remote=d.get("remote_files"),
        remote_err=d.get("remote_error"),
        site=site.get("name"),
        workers=d.get("workers"),
        remint=d.get("auto_remint"),
    )
)
if loc.get("dead"):
    print("ALERT dead_accounts={}".format(loc.get("dead")))
if d.get("remote_error"):
    print("ALERT remote_error={}".format(d.get("remote_error")))
' 2>/dev/null)

  if [[ -n "$status_out" ]]; then
    sig=""
    status_line=""
    while IFS= read -r line; do
      case "$line" in
        SIG\ *) sig=${line#SIG } ;;
        STATUS\ *) status_line=$line ;;
        ALERT\ *) echo "$line" ;;
      esac
    done <<< "$status_out"
    if [[ -n "$sig" && "$sig" != "$last_status_sig" ]]; then
      if [[ -n "$last_status_sig" ]]; then
        echo "STATUS_CHANGE $status_line"
      else
        echo "$status_line"
      fi
      last_status_sig=$sig
    elif [[ $((loop_n % heartbeat_every)) -eq 0 && -n "$status_line" ]]; then
      echo "HEARTBEAT $status_line at=$ts"
    fi
  fi

  # events: only warn/error/critical + remint/notify interesting; skip routine health/sync/quota info
  event_out=$(curl -sS --max-time 8 "$BASE/api/events?limit=40" 2>/dev/null | LAST_EVENT_ID="$last_event_id" python3 -c '
import sys, json, os
last = int(os.environ.get("LAST_EVENT_ID") or 0)
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit(0)
items = d.get("items") or []
new = [e for e in items if int(e.get("id") or 0) > last]
new.sort(key=lambda e: int(e.get("id") or 0))
skip_sources = {"worker-health", "sync", "worker-quota", "quota", "app", "worker"}
for e in new:
    lvl = (e.get("level") or "info").lower()
    src = e.get("source") or ""
    msg = str(e.get("message") or "")
    email = e.get("email") or ""
    is_alert_lvl = lvl in ("error", "critical", "warn", "warning")
    interesting = (
        is_alert_lvl
        or src in ("notify", "worker-remint", "remint-guard", "mint", "refresh")
        or "failed" in msg.lower()
        or "error" in msg.lower()
        or "circuit" in msg.lower()
    )
    # still skip pure routine worker-health even if somehow marked
    if src in skip_sources and not is_alert_lvl and "failed" not in msg.lower():
        continue
    if not interesting:
        continue
    prefix = "ALERT" if is_alert_lvl else "EVENT"
    print("{prefix} id={id} level={lvl} source={src} email={email} msg={msg} at={at}".format(
        prefix=prefix,
        id=e.get("id"),
        lvl=lvl,
        src=src,
        email=email,
        msg=msg,
        at=e.get("created_at"),
    ))
if items:
    print("CURSOR {}".format(items[0].get("id")))
' 2>/dev/null)
  if [[ -n "$event_out" ]]; then
    while IFS= read -r line; do
      case "$line" in
        CURSOR*) last_event_id=${line##* } ;;
        *) echo "$line" ;;
      esac
    done <<< "$event_out"
  fi

  # new stderr content (only real errors; ignore uvicorn bind spam if process already healthy)
  if [[ -f "$ERR" ]]; then
    size=$(wc -c < "$ERR" | tr -d ' ')
    if [[ "$size" -gt "$stderr_offset" ]]; then
      tail -c +"$((stderr_offset + 1))" "$ERR" 2>/dev/null | grep -E -i 'error|exception|traceback|critical|failed' | while IFS= read -r line; do
        # suppress bind-in-use noise when health is ok (stale launchd race)
        if echo "$line" | grep -qi 'address already in use' && [[ "$health" == "200" ]]; then
          continue
        fi
        echo "ALERT stderr $line"
      done
      stderr_offset=$size
    fi
  fi

  if ! lsof -iTCP:8787 -sTCP:LISTEN >/dev/null 2>&1; then
    echo "ALERT port_8787_not_listening at=$ts"
  fi

  sleep "$INTERVAL"
done
