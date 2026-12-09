#!lua name=redispulse

--[[
RedisPulse server-side metrics (Redis Functions).

Every window metric is computed inside Redis from per-minute, per-version
aggregates maintained at ingestion time:

  metrics:<version_id>:<minute_ms>  Hash      total, errors, latency_sum_ms
  latency:<version_id>:<minute_ms>  t-digest  latency distribution

Loaded by RedisEventStore.ensure_functions() (FUNCTION LOAD REPLACE).
]]

-- Lua numbers become integers in Redis replies, so floats are returned as
-- strings with enough digits to round-trip a double exactly.
local function num(x)
  return string.format('%.17g', x)
end

-- Add one latency to a minute's t-digest, creating it on first use.
--   KEYS[1] = latency:<version_id>:<minute_ms>
--   ARGV[1] = latency_ms, ARGV[2] = expire-at (unix seconds)
local function record_latency(keys, args)
  if redis.call('EXISTS', keys[1]) == 0 then
    redis.call('TDIGEST.CREATE', keys[1])
  end
  redis.call('TDIGEST.ADD', keys[1], args[1])
  redis.call('EXPIREAT', keys[1], args[2])
  return 1
end

-- All monitoring metrics of one version over the last n minutes.
--   KEYS[1]            = version:<version_id>
--   KEYS[2 .. n+1]     = metrics:<version_id>:<minute_ms>  (n minutes)
--   KEYS[n+2 .. 2n+1]  = latency:<version_id>:<minute_ms>  (same minutes)
--   KEYS[2n+2]         = scratch key for the merged digest (deleted)
--   ARGV[1] = n, ARGV[2] = window length in seconds
-- Returns nil for an unknown version, else a flat field/value list.
-- Fields that have no value (no traffic) are omitted.
local function window_metrics(keys, args)
  if redis.call('EXISTS', keys[1]) == 0 then
    return nil
  end

  local n = tonumber(args[1])
  local window_s = tonumber(args[2])
  local total, errors, latency_sum = 0, 0, 0
  local digests = {}

  for i = 1, n do
    local b = redis.call('HMGET', keys[1 + i], 'total', 'errors', 'latency_sum_ms')
    total = total + (tonumber(b[1]) or 0)
    errors = errors + (tonumber(b[2]) or 0)
    latency_sum = latency_sum + (tonumber(b[3]) or 0)

    local digest = keys[1 + n + i]
    if redis.call('EXISTS', digest) == 1 then
      digests[#digests + 1] = digest
    end
  end

  local out = {
    'request_count', tostring(total),
    'error_count', tostring(errors),
    'error_rate', num(total > 0 and errors / total or 0),
    'throughput_rps', num(total / window_s),
  }

  if total > 0 then
    out[#out + 1] = 'average_latency_ms'
    out[#out + 1] = num(latency_sum / total)
  end

  if #digests > 0 then
    local scratch = keys[2 * n + 2]
    redis.call('TDIGEST.MERGE', scratch, #digests, unpack(digests))
    local q = redis.call('TDIGEST.QUANTILE', scratch, '0.5', '0.95', '0.99')
    redis.call('DEL', scratch)

    local names = { 'p50_latency_ms', 'p95_latency_ms', 'p99_latency_ms' }
    for i = 1, 3 do
      out[#out + 1] = names[i]
      out[#out + 1] = q[i]
    end
  end

  return out
end

redis.register_function('record_latency', record_latency)
redis.register_function('window_metrics', window_metrics)
