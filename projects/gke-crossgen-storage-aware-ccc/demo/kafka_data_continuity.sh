#!/usr/bin/env bash
# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# Live Kafka Data Continuity & ISR Validation Helper.
#
# Proves zero write downtime and zero data loss across cross-generation
# storage rebalancing (n2/pd-balanced -> c4/hyperdisk-balanced) using a
# replicated Kafka topic (replication-factor=2, min.insync.replicas=1).
#
# Usage:
#   ./kafka_data_continuity.sh init      # Create topic + baseline messages + verify Isr: 0,1
#   ./kafka_data_continuity.sh produce   # Stream in-flight messages during rebalance (Ctrl+C to stop)
#   ./kafka_data_continuity.sh verify    # Verify Isr: 0,1 restored and zero sequence gaps via broker 1

set -o errexit
set -o nounset
set -o pipefail

NAMESPACE="${NAMESPACE:-default}"
TOPIC="${TOPIC:-crossgen-orders}"
PARTITIONS="${PARTITIONS:-2}"
REPLICATION_FACTOR="${REPLICATION_FACTOR:-2}"
BASELINE_COUNT="${BASELINE_COUNT:-10}"
INTERVAL_SECONDS="${INTERVAL_SECONDS:-2}"
COUNT="${COUNT:-0}"
EXPECTED_INFLIGHT="${EXPECTED_INFLIGHT:-0}"
ISR_WAIT_TIMEOUT="${ISR_WAIT_TIMEOUT:-90}"

BROKER0_POD="kafka-cluster-0"
BROKER1_POD="kafka-cluster-1"
BOOTSTRAP_ALL="kafka-cluster-0.kafka-headless.${NAMESPACE}.svc.cluster.local:9092,kafka-cluster-1.kafka-headless.${NAMESPACE}.svc.cluster.local:9092"
BROKER1_BOOTSTRAP="kafka-cluster-1.kafka-headless.${NAMESPACE}.svc.cluster.local:9092"

log() {
  echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

describe_topic() {
  kubectl exec -n "${NAMESPACE}" "${BROKER0_POD}" -- \
    /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server "${BOOTSTRAP_ALL}" \
    --describe \
    --topic "${TOPIC}"
}

print_isr_compact() {
  local desc
  desc=$(describe_topic 2>/dev/null || echo "")
  if [[ -z "${desc}" ]]; then
    return 0
  fi
  local summary
  summary=$(echo "${desc}" | awk '/Partition:/ {
    part=""; leader=""; isr="";
    for (i=1; i<=NF; i++) {
      if ($i == "Partition:") part=$(i+1);
      if ($i == "Leader:") leader=$(i+1);
      if ($i == "Isr:") isr=$(i+1);
    }
    printf "P%s(leader=%s,isr=%s) ", part, leader, isr;
  }')
  log "Topic '${TOPIC}' ISR status: ${summary}"
}

cmd_init() {
  log "Creating replicated topic '${TOPIC}' (partitions=${PARTITIONS}, rf=${REPLICATION_FACTOR}, min.insync.replicas=1)..."
  kubectl exec -n "${NAMESPACE}" "${BROKER0_POD}" -- \
    /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server "${BOOTSTRAP_ALL}" \
    --create \
    --if-not-exists \
    --topic "${TOPIC}" \
    --partitions "${PARTITIONS}" \
    --replication-factor "${REPLICATION_FACTOR}" \
    --config min.insync.replicas=1

  log "Producing ${BASELINE_COUNT} baseline messages with acks=all..."
  {
    for i in $(seq -w 1 "${BASELINE_COUNT}"); do
      printf 'pre-rebalance-%s ts=%s\n' "${i}" "$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
    done
  } | kubectl exec -i -n "${NAMESPACE}" "${BROKER0_POD}" -- \
    /opt/kafka/bin/kafka-console-producer.sh \
    --bootstrap-server "${BOOTSTRAP_ALL}" \
    --topic "${TOPIC}" \
    --producer-property acks=all \
    --producer-property linger.ms=0 >/dev/null

  log "Baseline messages committed. Current topic replication & ISR state:"
  describe_topic
}

cmd_produce() {
  local stop_requested=0
  trap 'stop_requested=1' INT TERM

  log "Streaming in-flight messages to '${TOPIC}' every ${INTERVAL_SECONDS}s (acks=all, min.insync.replicas=1)..."
  if [[ "${COUNT}" -gt 0 ]]; then
    log "Will stop after ${COUNT} messages."
  else
    log "Press Ctrl+C once rebalance completes to stop producing."
  fi

  local seq_num=0
  {
    while [[ "${stop_requested}" -eq 0 ]]; do
      seq_num=$((seq_num + 1))
      local msg
      msg=$(printf 'in-flight-%04d ts=%s' "${seq_num}" "$(date -u +'%Y-%m-%dT%H:%M:%SZ')")
      printf '%s\n' "${msg}"
      log "Sending -> ${msg}" >&2

      if ((seq_num % 5 == 0)); then
        print_isr_compact >&2
      fi

      if [[ "${COUNT}" -gt 0 && "${seq_num}" -ge "${COUNT}" ]]; then
        break
      fi
      sleep "${INTERVAL_SECONDS}" || break
    done
    log "Producer stopped cleanly after sending ${seq_num} in-flight message(s) (pass EXPECTED_INFLIGHT=${seq_num} to verify for tail-drop checking)." >&2
  } | (
    # Ignore SIGINT in the downstream producer so Ctrl+C exits the loop above,
    # closes stdin, and lets kafka-console-producer.sh flush pending records.
    trap '' INT
    exec kubectl exec -i -n "${NAMESPACE}" "${BROKER0_POD}" -- \
      /opt/kafka/bin/kafka-console-producer.sh \
      --bootstrap-server "${BOOTSTRAP_ALL}" \
      --topic "${TOPIC}" \
      --producer-property acks=all \
      --producer-property batch.size=1 \
      --producer-property linger.ms=0 \
      --producer-property retries=2147483647 \
      --producer-property delivery.timeout.ms=60000 >/dev/null
  )
}

cmd_verify() {
  log "Waiting up to ${ISR_WAIT_TIMEOUT}s for all partitions of '${TOPIC}' to reach full ISR (0,1)..."
  local elapsed=0
  local isr_ok="false"
  local desc=""

  while [[ "${elapsed}" -le "${ISR_WAIT_TIMEOUT}" ]]; do
    desc=$(describe_topic 2>/dev/null || echo "")
    local part_lines synced_lines
    part_lines=$(echo "${desc}" | grep -c "Partition:" || true)
    synced_lines=$(echo "${desc}" | grep -c -E "Isr:[[:space:]]+(0,1|1,0)([[:space:]]|$)" || true)
    if [[ "${part_lines}" -ge "${PARTITIONS}" && "${synced_lines}" -eq "${part_lines}" ]]; then
      isr_ok="true"
      break
    fi
    sleep 3
    elapsed=$((elapsed + 3))
  done

  echo "${desc}"
  if [[ "${isr_ok}" != "true" ]]; then
    log "ERROR: Not all partitions reached full ISR (0,1) within ${ISR_WAIT_TIMEOUT}s."
    exit 1
  fi
  log "Full ISR (0,1) confirmed across both brokers."

  log "Consuming all messages from beginning via '${BROKER1_POD}' (${BROKER1_BOOTSTRAP})..."
  local consumed
  consumed=$(kubectl exec -n "${NAMESPACE}" "${BROKER1_POD}" -- \
    /opt/kafka/bin/kafka-console-consumer.sh \
    --bootstrap-server "${BROKER1_BOOTSTRAP}" \
    --topic "${TOPIC}" \
    --from-beginning \
    --timeout-ms 5000 2>/dev/null || true)

  local total_count pre_count inflight_count
  total_count=$(echo "${consumed}" | grep -c -E '^(pre-rebalance|in-flight)-' || true)
  pre_count=$(echo "${consumed}" | grep -c '^pre-rebalance-' || true)
  inflight_count=$(echo "${consumed}" | grep -c '^in-flight-' || true)

  log "Verification Summary (read from ${BROKER1_POD}):"
  log "  Total demo messages read:  ${total_count}"
  log "  pre-rebalance-* messages:  ${pre_count}"
  log "  in-flight-* messages:      ${inflight_count}"

  # Verify zero sequence gaps in pre-rebalance-* and in-flight-* sequences
  local gap_check
  gap_check=$(echo "${consumed}" | awk -v expected_inf="${EXPECTED_INFLIGHT}" '
    /^pre-rebalance-/ {
      split($1, a, "-");
      n = a[3] + 0;
      pre[n] = 1;
      if (n > max_pre) max_pre = n;
    }
    /^in-flight-/ {
      split($1, a, "-");
      n = a[3] + 0;
      inf[n] = 1;
      if (n > max_inf) max_inf = n;
    }
    END {
      missing = 0;
      for (i = 1; i <= max_pre; i++) {
        if (!(i in pre)) {
          printf("MISSING pre-rebalance-%d\n", i);
          missing++;
        }
      }
      target_inf = (expected_inf + 0 > max_inf ? expected_inf + 0 : max_inf);
      for (i = 1; i <= target_inf; i++) {
        if (!(i in inf)) {
          printf("MISSING in-flight-%04d\n", i);
          missing++;
        }
      }
      if (missing == 0) {
        printf("OK pre=1..%d inflight=1..%d\n", max_pre, target_inf);
      }
    }
  ')

  if [[ "${gap_check}" != OK* ]]; then
    log "ERROR: Data continuity gap detected!"
    echo "${gap_check}"
    exit 1
  fi

  if [[ "${pre_count}" -lt "${BASELINE_COUNT}" ]]; then
    log "ERROR: Expected at least ${BASELINE_COUNT} pre-rebalance messages, found ${pre_count}."
    exit 1
  fi

  if [[ "${inflight_count}" -lt 1 ]]; then
    log "ERROR: Expected at least 1 in-flight message, found ${inflight_count}."
    exit 1
  fi

  log "Data integrity verified: ${gap_check} (0 gaps, 0 lost messages)."
}

usage() {
  echo "Usage: $0 {init|produce|verify}"
  exit 1
}

case "${1:-}" in
init)
  cmd_init
  ;;
produce)
  cmd_produce
  ;;
verify)
  cmd_verify
  ;;
*)
  usage
  ;;
esac
