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

# Current Redis server time in milliseconds.
now_ms() {
    local redis_time seconds microseconds

    redis_time=$($REDIS_CLI --raw TIME) || return 1

    seconds=$(printf '%s\n' "$redis_time" | sed -n '1p')
    microseconds=$(printf '%s\n' "$redis_time" | sed -n '2p')

    if [[ ! "$seconds" =~ ^[0-9]+$ ||
          ! "$microseconds" =~ ^[0-9]+$ ]]; then
        echo "Failed to retrieve Redis server time" >&2
        return 1
    fi

    echo $(( 10#$seconds * 1000 + 10#$microseconds / 1000 ))
}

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
