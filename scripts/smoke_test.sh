#!/usr/bin/env bash
# 接口冒烟测试：健康检查 -> 场景列表 -> 创建调度 -> SSE 轨迹 -> 人工审批 -> 报告 -> 评测
#
# 注意：
#   1. 请求体里的中文要写成 UTF-8 临时文件后用 --data-binary 提交，
#      避免 Windows 命令行按本地代码页（GBK）编码导致后端 JSON 解析失败；
#   2. 审批人等字段一律用 ASCII，避免 shell 编码问题。

set -uo pipefail

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

BASE_URL="${BASE_URL:-http://localhost:8000}"
API="${BASE_URL}/api/v1"
PASS=0
FAIL=0
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

check() {
  local name="$1"
  local ok="$2"
  local detail="${3:-}"
  if [ "$ok" = "1" ]; then
    printf 'PASS  %s\n' "$name"
    PASS=$((PASS + 1))
  else
    printf 'FAIL  %s  %s\n' "$name" "$detail"
    FAIL=$((FAIL + 1))
  fi
}

json_get() {
  python -X utf8 -c "import json,sys;d=json.load(sys.stdin);print(eval('d'+sys.argv[1]))" "$1" 2>/dev/null
}

printf '=== 1. 健康检查 ===\n'
HEALTH="$(curl -s "$API/health")"
STATUS="$(echo "$HEALTH" | json_get "['status']")"
check "健康检查返回 ok" "$([ "$STATUS" = "ok" ] && echo 1 || echo 0)" "$HEALTH"

printf '=== 2. 场景列表 ===\n'
SCENARIOS="$(curl -s "$API/scenarios")"
COUNT="$(echo "$SCENARIOS" | python -X utf8 -c "import json,sys;print(len(json.load(sys.stdin)))" 2>/dev/null)"
check "场景列表可读（${COUNT} 个）" "$([ "${COUNT:-0}" -ge 10 ] && echo 1 || echo 0)" "$SCENARIOS"

printf '=== 3. 创建调度运行（注入配送员故障） ===\n'
cat > "$TMP_DIR/run.json" <<'JSON'
{"scenario_id":"S07","anomaly":{"type":"courier_breakdown","target":"C02","params":{}}}
JSON
RUN_JSON="$(curl -s -X POST "$API/dispatch/runs" -H 'Content-Type: application/json' --data-binary "@$TMP_DIR/run.json")"
RUN_ID="$(echo "$RUN_JSON" | json_get "['run_id']")"
check "创建运行返回 run_id" "$([ -n "${RUN_ID:-}" ] && echo 1 || echo 0)" "$RUN_JSON"

printf '=== 4. SSE 执行轨迹 ===\n'
TRACE="$(curl -s -N --max-time 25 "$API/dispatch/runs/$RUN_ID/events")"
STEPS="$(echo "$TRACE" | grep -c '"type": "trace"')"
check "收到轨迹步骤（${STEPS} 步）" "$([ "${STEPS:-0}" -ge 5 ] && echo 1 || echo 0)" ""
echo "$TRACE" | grep -o '"agent": "[a-z_]*"' | sort -u | sed 's/^/      /'

printf '=== 5. 人工审批 ===\n'
PENDING="$(curl -s "$API/human/pending?run_id=$RUN_ID")"
ACTION_ID="$(echo "$PENDING" | python -X utf8 -c "
import json,sys
items=json.load(sys.stdin)
print(items[0]['id'] if items else '')
" 2>/dev/null)"
check "存在待审批动作" "$([ -n "${ACTION_ID:-}" ] && echo 1 || echo 0)" "$PENDING"
if [ -n "${ACTION_ID:-}" ]; then
  cat > "$TMP_DIR/approve.json" <<JSON
{"run_id":"$RUN_ID","action_id":"$ACTION_ID","approved_by":"ops-lead","reason":""}
JSON
  APPROVE="$(curl -s -X POST "$API/human/approve" -H 'Content-Type: application/json' --data-binary "@$TMP_DIR/approve.json")"
  OK="$(echo "$APPROVE" | json_get "['ok']")"
  check "批准动作成功" "$([ "$OK" = "True" ] && echo 1 || echo 0)" "$APPROVE"
  # 可能还有后续待审批动作（例如改派后又触发新的高风险动作），逐个批准
  for _ in 1 2 3 4 5; do
    sleep 2
    NEXT="$(curl -s "$API/human/pending?run_id=$RUN_ID" | python -X utf8 -c "
import json,sys
items=json.load(sys.stdin)
print(items[0]['id'] if items else '')
" 2>/dev/null)"
    [ -z "${NEXT:-}" ] && break
    cat > "$TMP_DIR/approve.json" <<JSON
{"run_id":"$RUN_ID","action_id":"$NEXT","approved_by":"ops-lead","reason":""}
JSON
    curl -s -X POST "$API/human/approve" -H 'Content-Type: application/json' --data-binary "@$TMP_DIR/approve.json" > /dev/null
  done
fi

printf '=== 6. 运行结果 ===\n'
sleep 2
DETAIL="$(curl -s "$API/dispatch/runs/$RUN_ID")"
RUN_STATUS="$(echo "$DETAIL" | json_get "['status']")"
REPLANS="$(echo "$DETAIL" | json_get "['replans']")"
SUMMARY="$(echo "$DETAIL" | python -X utf8 -c "import json,sys;print((json.load(sys.stdin).get('report') or {}).get('summary',''))" 2>/dev/null)"
check "运行完成（status=${RUN_STATUS}）" "$([ "$RUN_STATUS" = "done" ] && echo 1 || echo 0)" "$DETAIL"
check "触发动态重规划（${REPLANS} 次）" "$([ "${REPLANS:-0}" -ge 1 ] && echo 1 || echo 0)" ""
check "生成复盘报告" "$([ -n "$SUMMARY" ] && echo 1 || echo 0)" ""

printf '=== 7. 异常与动作查询 ===\n'
ANOMALIES="$(curl -s "$API/anomaly?run_id=$RUN_ID")"
ANOM_COUNT="$(echo "$ANOMALIES" | python -X utf8 -c "import json,sys;print(len(json.load(sys.stdin)))" 2>/dev/null)"
check "异常事件可查询（${ANOM_COUNT} 条）" "$([ "${ANOM_COUNT:-0}" -ge 1 ] && echo 1 || echo 0)" ""

printf '=== 8. 评测 ===\n'
cat > "$TMP_DIR/eval.json" <<'JSON'
{"chains":["harness","baseline"],"write_report":true}
JSON
EVAL="$(curl -s -X POST "$API/eval/run" -H 'Content-Type: application/json' --data-binary "@$TMP_DIR/eval.json")"
SUCCESS="$(echo "$EVAL" | json_get "['chains']['harness']['success_rate']")"
GROUNDING="$(echo "$EVAL" | json_get "['chains']['harness']['grounding']")"
REPORT="$(echo "$EVAL" | json_get "['report_path']")"
check "评测完成（Harness 成功率=${SUCCESS}）" "$([ -n "${SUCCESS:-}" ] && echo 1 || echo 0)" "$EVAL"
check "数值接地性达标（${GROUNDING}）" "$(python -X utf8 -c "import sys;print(1 if float(sys.argv[1])>=0.95 else 0)" "${GROUNDING:-0}")" ""
check "评测报告已生成" "$([ -n "${REPORT:-}" ] && echo 1 || echo 0)" "$REPORT"

printf '\n汇总：通过 %s，失败 %s\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
