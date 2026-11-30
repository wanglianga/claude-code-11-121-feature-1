#!/usr/bin/env bash
# 端到端场景演练（针对干净的第 2 场次 perf_id=2）
set -uo pipefail
B=http://127.0.0.1:8000
P=2
pass=0; fail=0
check(){ if [ "$1" = "$2" ]; then echo "  ✅ $3 ($1)"; pass=$((pass+1)); else echo "  ❌ $3 期望[$2] 实际[$1]"; fail=$((fail+1)); fi; }

echo "== 0. 验证前端 Vite 代理 /api -> 后端 =="
curl -s http://127.0.0.1:5173/api/health; echo

echo "== 1. 题设推荐格局（场次1）：A排仅空1,2；C排仅空4,5 =="
curl -s "$B/performances/1/recommend?party_size=2&zone_code=VIP" \
 | jq -r '"  靠前优先首推: \(.front_first[0].row)排\(.front_first[0].cols|tostring) 排距\(.front_first[0].row_rank) 中心偏离\(.front_first[0].center_deviation)",
          "  居中优先首推: \(.center_first[0].row)排\(.center_first[0].cols|tostring) 排距\(.center_first[0].row_rank) 中心偏离\(.center_first[0].center_deviation)"'

echo "== 2. 跨过道申请（A2 与 A3 之间有过道）必须被拒 =="
code=$(curl -s -o /tmp/r.json -w "%{http_code}" -X POST "$B/orders/hold" -H 'Content-Type: application/json' \
  -d '{"performance_id":2,"seat_ids":[10,11],"customer_name":"跨道"}')
check "$code" "409" "跨过道留座返回 409"
jq -r '"  原因: \(.detail)"' /tmp/r.json

echo "== 3. 两个浏览器争最后一组连座（D1,D2） =="
# 先占满 D3-D8，使 D1,D2 成为最后一组同区连座（D 排为 STD 区）
curl -s -X POST "$B/orders/hold" -H 'Content-Type: application/json' -d '{"performance_id":2,"seat_ids":[27,28,29,30],"customer_name":"占D3-6"}' >/dev/null
curl -s -X POST "$B/orders/hold" -H 'Content-Type: application/json' -d '{"performance_id":2,"seat_ids":[31,32],"customer_name":"占D7-8"}' >/dev/null
o1=$(curl -s -X POST "$B/orders/hold" -H 'Content-Type: application/json' -d '{"performance_id":2,"seat_ids":[25,26],"customer_name":"浏览器1"}')
s1=$(echo "$o1" | jq -r .status); check "$s1" "created" "浏览器1 抢到 D1,D2"
oid1=$(echo "$o1" | jq -r .id)
code=$(curl -s -o /tmp/r.json -w "%{http_code}" -X POST "$B/orders/hold" -H 'Content-Type: application/json' -d '{"performance_id":2,"seat_ids":[25,26],"customer_name":"浏览器2"}')
check "$code" "409" "浏览器2 争同一组被整组退回"
jq -r '"  原因: \(.detail)"' /tmp/r.json

echo "== 4. 支付成功但响应丢失：同幂等键重发只产生一笔受理 =="
r1=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$oid1,\"idempotency_key\":\"e2e-lost-$oid1\"}")
r2=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$oid1,\"idempotency_key\":\"e2e-lost-$oid1\"}")
p1=$(echo "$r1"|jq -r .payment_no); p2=$(echo "$r2"|jq -r .payment_no)
check "$p1" "$p2" "重复提交返回同一受理凭据"
# 凭幂等键查询原请求
q=$(curl -s "$B/payments/idempotency/e2e-lost-$oid1" | jq -r .payment_no)
check "$q" "$p1" "通知丢失后可凭幂等键查询原请求"

echo "== 5. 支付中跨越留座时钟（+30 分钟）座位不转卖，再成功出票 =="
curl -s -X POST "$B/clock/advance" -H 'Content-Type: application/json' -d '{"minutes":30}' >/dev/null
st=$(curl -s "$B/performances/2/seatmap" | jq -r '.seats[]|select(.id==25).status')
check "$st" "paying" "支付中座位跨过留座期仍受保护"
curl -s -X POST "$B/payments/receipts/$p1/succeed" -H 'Content-Type: application/json' -d '{"note":"模拟成功"}' >/dev/null
ost=$(curl -s "$B/orders/$oid1" | jq -r .status)
check "$ost" "paid" "支付成功订单转 paid"
nt=$(curl -s "$B/orders/$oid1" | jq -r '.tickets|length')
check "$nt" "2" "按座位生成 2 张独立票"

echo "== 6. 超时后晚成功：先撤销释放，再收到成功 -> 退款待办，不回写未售 =="
o2=$(curl -s -X POST "$B/orders/hold" -H 'Content-Type: application/json' -d '{"performance_id":2,"seat_ids":[3,4],"customer_name":"晚到"}')
oid2=$(echo "$o2"|jq -r .id)
p3=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$oid2}" | jq -r .payment_no)
curl -s -X POST "$B/payments/receipts/$p3/cancel" -H 'Content-Type: application/json' -d '{"note":"先撤销"}' >/dev/null
freed=$(curl -s "$B/performances/2/seatmap" | jq -r '.seats[]|select(.id==3).status')
check "$freed" "available" "撤销后座位已释放"
curl -s -X POST "$B/payments/receipts/$p3/succeed" -H 'Content-Type: application/json' -d '{"note":"成功晚到"}' >/dev/null
o2st=$(curl -s "$B/orders/$oid2" | jq -r .status)
check "$o2st" "refunded" "晚到成功 -> 退款态（非从未售出）"
nrf=$(curl -s "$B/payments/refunds" | jq -r "[.[]|select(.order_id==$oid2)]|length")
check "$nrf" "1" "生成 1 笔退款待办"
freed2=$(curl -s "$B/performances/2/seatmap" | jq -r '.seats[]|select(.id==3).status')
check "$freed2" "available" "晚到成功不重新占座"

echo "== 7. 多人票分次进场：订单 $oid1 的 2 张票先检 1 张 =="
c1=$(curl -s "$B/orders/$oid1" | jq -r '.tickets[0].ticket_code')
c2=$(curl -s "$B/orders/$oid1" | jq -r '.tickets[1].ticket_code')
a1=$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$c1\",\"performance_id\":2,\"gate\":\"A\"}" | jq -r .allowed)
check "$a1" "true" "第一张票首次检入放行"
dup=$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$c1\",\"performance_id\":2,\"gate\":\"B\"}")
check "$(echo "$dup"|jq -r .already_checked)" "true" "重复扫码返回原检入事实"
check "$(echo "$dup"|jq -r .gate)" "A" "重复扫码保留原闸口事实"
arr=$(curl -s "$B/checkin/attendance/2" | jq -r ".orders[]|select(.order_id==$oid1).arrival_status")
check "$arr" "partial" "仅 1/2 入场 -> 部分到场（非全部到齐）"
curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$c2\",\"performance_id\":2,\"gate\":\"A\"}" >/dev/null
arr2=$(curl -s "$B/checkin/attendance/2" | jq -r ".orders[]|select(.order_id==$oid1).arrival_status")
check "$arr2" "all_arrived" "第二张检入后全部到齐"

echo "== 8. 旧场次票 / 退款停用票 拒绝入场 =="
# 用场次1的票在场次2检票
oldcode=$(curl -s "$B/orders/1" | jq -r '.tickets[0].ticket_code // empty')
if [ -n "$oldcode" ]; then
  reason=$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$oldcode\",\"performance_id\":2}" | jq -r .allowed)
  check "$reason" "false" "旧场次票在本场被拒"
fi
# 退款停用票：对已支付订单 $oid1 撤销退款，其票全部停用，再扫码必须被拒
curl -s -X POST "$B/payments/receipts/$p1/cancel" -H 'Content-Type: application/json' -d '{"note":"支付后撤销退款"}' >/dev/null
rev=$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$c2\",\"performance_id\":2}" | jq -r .allowed)
check "$rev" "false" "退款停用票在检票口被拒"
# 重置模拟时钟回真实时间，避免影响后续手动操作
curl -s -X POST "$B/clock/reset" -H 'Content-Type: application/json' >/dev/null
echo "  （已将模拟时钟重置为真实时间）"

echo
echo "通过 $pass 项，失败 $fail 项"
exit $fail
