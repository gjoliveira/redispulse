# Shared helpers for the native Redis CLI query scripts.
#
# Sourced by every 00..50 script and by run_all.sh. It decides how to reach
# Redis and provides small helpers that print each command before running it,
# so the output doubles as a readable transcript for the report and demo.
#
# Connection: set REDIS_CLI to override. Otherwise we use the host `redis-cli`
# if present, else fall back to the Redis container from compose.yaml.

if [ -n "${REDIS_CLI:-}" ]; then
    :
elif command -v redis-cli >/dev/null 2>&1; then
    REDIS_CLI="redis-cli -u ${REDIS_URL:-redis://127.0.0.1:6379}"
else
    REDIS_CLI="docker compose exec -T redis redis-cli"
fi

# Fixed identifiers for the demonstration data. They contain "cli" so they
# never collide with the application's own data (llm-*, conv-*, code-*),
# which means these scripts are safe to run against the development Redis.
MODEL="cli-demo"
V1="cli-v1"
V2="cli-v2"

# Current time in milliseconds. Event timestamps are derived from this so the
# data always falls inside the 24-hour ingestion window, whatever the hour.
now_ms() { echo $(( $(date +%s) * 1000 )); }

# Floor a millisecond timestamp to the start of its minute (metric bucketing).
minute_of() { echo $(( $1 / 60000 * 60000 )); }

# --- output helpers ---------------------------------------------------------

# Banner for a query group.
section() { printf '\n============================================================\n%s\n============================================================\n' "$*"; }

# A short explanatory line (shown as a comment).
note() { printf '# %s\n' "$*"; }

# Run a Redis command, echoing it first as `redis-cli ...` for readability.
# The real connection prefix may differ (docker), but the command shown is
# exactly what you would type at a redis-cli prompt.
run() {
    printf '\n> redis-cli %s\n' "$*"
    $REDIS_CLI "$@"
}
