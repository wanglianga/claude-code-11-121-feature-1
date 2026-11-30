#!/usr/bin/env bash
# 换票办理端到端演示（需先 python -m app.seed --reset 恢复干净演示数据，并启动后端 8000）
#
# 题目场景对应（价区：STD 5800 分 = 58 元，VIP 8800 分 = 88 元；题目 80→100 元示例同构）：
#   场景1  hold 路线·低价换高价：临占新座拒绝第二人，补差额后原子停旧启新，旧码停用
#   场景2  换票与原票扫码竞争：原票一旦检入，未生效换票整体停止并释放临占
#   场景3  目标售罄：发起被拒，旧票毫发无损
#   场景4  补款成功丢通知 + 重复取消：幂等重发同凭据；取消后晚到成功 -> 退款待办（已收款不抹掉）
#   场景5  高价换低价 + 退款失败：差额退款独立跟踪，failed 可重试，不丢款
#   场景6  credit 路线·目标被抢：尚未占位可失去目标，但 5800 信用必须保住，可重新选位
#   场景7  恢复旧票与信用退现金：旧座仍空可恢复；被买走则不能取回，信用退现金
set -uo pipefail
B=http://127.0.0.1:8000
pass=0; fail=0
check(){ if [ "$1" = "$2" ]; then echo "  ✅ $3 ($1)"; pass=$((pass+1)); else echo "  ❌ $3 期望[$2] 实际[$1]"; fail=$((fail+1)); fi; }
note(){ echo "  💡 $1"; }

# 买一张已支付的票：$1=场次 $2=座位id $3=购票人；输出 "order_id ticket_code"
buy_paid(){
  local o oid p tcode
  o=$(curl -s -X POST "$B/orders/hold" -H 'Content-Type: application/json' \
        -d "{\"performance_id\":$1,\"seat_ids\":[$2],\"customer_name\":\"$3\"}")
  oid=$(echo "$o" | jq -r .id)
  p=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' \
        -d "{\"order_id\":$oid}" | jq -r .payment_no)
  curl -s -X POST "$B/payments/receipts/$p/succeed" -H 'Content-Type: application/json' -d '{"note":"购票款"}' >/dev/null
  tcode=$(curl -s "$B/orders/$oid" | jq -r '.tickets[0].ticket_code')
  echo "$oid $tcode"
}
seat_status(){ curl -s "$B/performances/$1/seatmap" | jq -r ".seats[]|select(.id==$2).status"; }
exget(){ curl -s "$B/exchanges/$1" | jq -r "$2"; }

echo "================================================================"
echo "场景1 hold 路线·低价换高价（STD 58元 -> VIP 88元，补差额 30元）"
echo "================================================================"
read -r oid1 tkt1 <<< "$(buy_paid 1 25 "换票观众1")"   # 场次1 D1 STD 5800
note "已购旧票 $tkt1（场次1 D1，58元，已支付）"
check "$(curl -s "$B/exchanges/eligibility/$tkt1" | jq -r .eligible)" "true" "仅已付未检入未退款的票可进入办理"
ex1=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt1\",\"mode\":\"hold\",\"accept_terms\":true,\"idempotency_key\":\"e2e-ex1\",\"target_performance_id\":2,\"target_seat_id\":1}")
exid1=$(echo "$ex1" | jq -r .id)
check "$(echo "$ex1" | jq -r .status)" "awaiting_payment" "发起后：临占新座+保留旧票，待差额确认"
check "$(echo "$ex1" | jq -r .diff_cents)" "3000" "低价换高价只收差额 30元"
ex1b=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt1\",\"mode\":\"hold\",\"accept_terms\":true,\"idempotency_key\":\"e2e-ex1\",\"target_performance_id\":2,\"target_seat_id\":1}")
check "$(echo "$ex1b" | jq -r .exchange_no)" "$(echo "$ex1" | jq -r .exchange_no)" "同一办理重试（同幂等键）不多发办理单"
code=$(curl -s -o /tmp/r.json -w "%{http_code}" -X POST "$B/orders/hold" -H 'Content-Type: application/json' \
  -d '{"performance_id":2,"seat_ids":[1],"customer_name":"第二人"}')
check "$code" "409" "目标在差额支付前被第二人申请：新座临占拒绝第二人"
check "$(exget "$exid1" .old.revoked)" "false" "差额确认前旧票仍在可用集合（保障仍在）"
note "当前呈现：旧票有效 + 新座临占中，两处席位都不能卖"
newoid1=$(echo "$ex1" | jq -r .new_order.id)
r1=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$newoid1,\"idempotency_key\":\"e2e-ex1-topup\"}")
r2=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$newoid1,\"idempotency_key\":\"e2e-ex1-topup\"}")
check "$(echo "$r2" | jq -r .payment_no)" "$(echo "$r1" | jq -r .payment_no)" "补款丢通知重发：同幂等键返回同一受理凭据"
check "$(echo "$r1" | jq -r .amount_cents)" "3000" "补款凭据金额=差额 30元（非全价）"
curl -s -X POST "$B/payments/receipts/$(echo "$r1" | jq -r .payment_no)/succeed" -H 'Content-Type: application/json' -d '{"note":"补款成功"}' >/dev/null
check "$(exget "$exid1" .status)" "completed" "差额收退确认后：原子停旧启新"
check "$(exget "$exid1" .old.revoked)" "true" "旧票退出可用集合（旧检票码即刻失效）"
check "$(seat_status 1 25)" "available" "旧座 D1 已释放"
check "$(seat_status 2 1)" "sold" "新座 A1 已售出"
newcode1=$(exget "$exid1" .new_ticket.ticket_code)
check "$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$tkt1\",\"performance_id\":1}" | jq -r .allowed)" "false" "旧检票码停用后即使离线页面仍显示也不可再检入"
check "$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$newcode1\",\"performance_id\":2}" | jq -r .allowed)" "true" "新票可正常检入"
note "资金：旧票 58元 + 补款 30元 = 新票 88元；票资格：旧票停用、新票生效，替换关系明确"

echo
echo "================================================================"
echo "场景2 换票与原票扫码竞争：原票检入 -> 未生效换票整体停止"
echo "================================================================"
read -r oid2 tkt2 <<< "$(buy_paid 1 26 "竞争观众")"   # 场次1 D2
ex2=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt2\",\"mode\":\"hold\",\"accept_terms\":true,\"target_performance_id\":2,\"target_seat_id\":2}")
exid2=$(echo "$ex2" | jq -r .id)
check "$(seat_status 2 2)" "held" "换票办理中：新座 A2 已临占"
check "$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$tkt2\",\"performance_id\":1}" | jq -r .allowed)" "true" "hold 路线确认前旧票仍有效，扫码放行（观众入场）"
check "$(exget "$exid2" .status)" "canceled" "原票已检入：尚未生效的换票整体停止"
check "$(seat_status 2 2)" "available" "临占已释放，新座可再售"
code=$(curl -s -o /tmp/r.json -w "%{http_code}" -X POST "$B/exchanges/$exid2/confirm")
check "$code" "409" "已停止的换票不能再确认生效"
note "资金：无补款发生，旧票 58元已检入使用；票资格：旧票已检入，新票从未发放"

echo
echo "================================================================"
echo "场景3 目标售罄：目标座位已被占，发起被拒，旧票无损"
echo "================================================================"
read -r oid3 tkt3 <<< "$(buy_paid 1 27 "售罄观众")"   # 场次1 D3
curl -s -X POST "$B/orders/hold" -H 'Content-Type: application/json' -d '{"performance_id":2,"seat_ids":[25],"customer_name":"占座路人"}' >/dev/null
code=$(curl -s -o /tmp/r.json -w "%{http_code}" -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt3\",\"mode\":\"hold\",\"accept_terms\":true,\"target_performance_id\":2,\"target_seat_id\":25}")
check "$code" "409" "目标售罄：发起被拒"
check "$(curl -s "$B/exchanges/eligibility/$tkt3" | jq -r .eligible)" "true" "旧票毫发无损，仍可再次发起或正常使用"
note "资金：无任何收付；票资格：旧票有效，不占新座"

echo
echo "================================================================"
echo "场景4 补款成功丢通知 + 重复取消：已实际收款不随取消抹掉"
echo "================================================================"
read -r oid4 tkt4 <<< "$(buy_paid 1 28 "丢通知观众")"   # 场次1 D4
ex4=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt4\",\"mode\":\"hold\",\"accept_terms\":true,\"target_performance_id\":2,\"target_seat_id\":3}")
exid4=$(echo "$ex4" | jq -r .id)
newoid4=$(echo "$ex4" | jq -r .new_order.id)
p1=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$newoid4,\"idempotency_key\":\"e2e-ex4-topup\"}" | jq -r .payment_no)
p2=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$newoid4,\"idempotency_key\":\"e2e-ex4-topup\"}" | jq -r .payment_no)
check "$p2" "$p1" "补款受理丢响应：同幂等键重发只产生一笔受理"
q=$(curl -s "$B/payments/idempotency/e2e-ex4-topup" | jq -r .payment_no)
check "$q" "$p1" "通知丢失后可凭幂等键查询原请求"
curl -s -X POST "$B/exchanges/$exid4/cancel" >/dev/null
check "$(exget "$exid4" .status)" "canceled" "观众等不及取消：临占释放、旧票仍有效"
check "$(seat_status 2 3)" "available" "新座 A3 已释放"
nrf0=$(curl -s "$B/payments/refunds" | jq "[.[]|select(.order_id==$newoid4)]|length")
curl -s -X POST "$B/exchanges/$exid4/cancel" >/dev/null
check "$(exget "$exid4" .status)" "canceled" "重复取消幂等：状态不变"
nrf1=$(curl -s "$B/payments/refunds" | jq "[.[]|select(.order_id==$newoid4)]|length")
check "$nrf1" "$nrf0" "重复取消不重复登记退款"
curl -s -X POST "$B/payments/receipts/$p1/succeed" -H 'Content-Type: application/json' -d '{"note":"成功通知晚到"}' >/dev/null
nrf2=$(curl -s "$B/payments/refunds" | jq "[.[]|select(.order_id==$newoid4)]|length")
check "$nrf2" "1" "取消后晚到成功：已实际收款不抹掉 -> 退款待办 30元"
check "$(seat_status 2 3)" "available" "晚到成功不重新占座"
rfid=$(curl -s "$B/payments/refunds" | jq -r "[.[]|select(.order_id==$newoid4)][0].id")
check "$(curl -s -X POST "$B/payments/refunds/$rfid/process" -H 'Content-Type: application/json' -d '{}' | jq -r .status)" "done" "退款待办办理完成"
check "$(exget "$exid4" .old.revoked)" "false" "旧票仍有效：观众有票、款项已退，不无票无款"
note "资金：补款 30元实收后全退；票资格：旧票有效，新票从未发放"

echo
echo "================================================================"
echo "场景5 高价换低价（VIP 88元 -> STD 58元）+ 退款失败重试"
echo "================================================================"
read -r oid5 tkt5 <<< "$(buy_paid 1 1 "降级观众")"   # 场次1 A1 VIP 8800
ex5=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt5\",\"mode\":\"hold\",\"accept_terms\":true,\"target_performance_id\":2,\"target_seat_id\":26}")
exid5=$(echo "$ex5" | jq -r .id)
check "$(echo "$ex5" | jq -r .diff_cents)" "-3000" "高价换低价：差额 -30元待退"
curl -s -X POST "$B/exchanges/$exid5/confirm" >/dev/null
check "$(exget "$exid5" .status)" "completed" "确认后原子停旧启新，退款不阻塞换票生效"
rfid5=$(curl -s "$B/exchanges/$exid5" | jq -r "[.refund_tasks[]|select(.amount_cents==3000)][0].id")
check "$(curl -s "$B/payments/refunds" | jq -r ".[]|select(.id==$rfid5).status")" "pending" "差额退款 30元 独立待办跟踪"
check "$(curl -s -X POST "$B/payments/refunds/$rfid5/process" -H 'Content-Type: application/json' -d '{"simulate_fail":true}' | jq -r .status)" "failed" "退款渠道失败：标记 failed，待办不丢"
check "$(curl -s -X POST "$B/payments/refunds/$rfid5/process" -H 'Content-Type: application/json' -d '{}' | jq -r .status)" "done" "失败可重试：重办成功"
note "资金：旧票 88元已收，新票 58元，差额 30元经独立待办退还；失败不丢款"

echo
echo "================================================================"
echo "场景6 credit 路线：目标被抢可失去目标，但信用必须保住"
echo "================================================================"
read -r oid6 tkt6 <<< "$(buy_paid 1 29 "信用观众")"   # 场次1 D5 STD 5800
ex6=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt6\",\"mode\":\"credit\",\"accept_terms\":true,\"idempotency_key\":\"e2e-ex6\"}")
exid6=$(echo "$ex6" | jq -r .id)
check "$(echo "$ex6" | jq -r .status)" "credit_issued" "信用路线：旧票停用、旧座释放、等额信用已立"
check "$(echo "$ex6" | jq -r .credit.remaining_cents)" "5800" "可退信用 58元（等额旧票）"
check "$(seat_status 1 29)" "available" "旧座 D5 已释放（少占席位）"
buy_paid 2 4 "抢座路人" >/dev/null   # 目标 A4 被他人买走
code=$(curl -s -o /tmp/r.json -w "%{http_code}" -X POST "$B/exchanges/$exid6/purchase" -H 'Content-Type: application/json' \
  -d '{"target_performance_id":2,"target_seat_id":4}')
check "$code" "409" "信用路线尚未占位：目标被抢则失去目标"
check "$(exget "$exid6" .credit.remaining_cents)" "5800" "失去目标但 5800 信用分文未动（不无票无款）"
ex6b=$(curl -s -X POST "$B/exchanges/$exid6/purchase" -H 'Content-Type: application/json' \
  -d '{"target_performance_id":2,"target_seat_id":5}')
check "$(echo "$ex6b" | jq -r .status)" "purchasing" "重新选位 A5：原子留座+信用抵扣，待补差额"
check "$(echo "$ex6b" | jq -r .credit_applied_cents)" "5800" "信用全额抵扣 58元"
check "$(seat_status 2 5)" "held" "新座 A5 已原子留座，他人不可占"
newoid6=$(echo "$ex6b" | jq -r .new_order.id)
p6=$(curl -s -X POST "$B/payments/submit" -H 'Content-Type: application/json' -d "{\"order_id\":$newoid6}" | jq -r .payment_no)
check "$(curl -s "$B/payments/receipts/$p6" | jq -r .amount_cents)" "3000" "差额 30元 走普通受理支付"
curl -s -X POST "$B/payments/receipts/$p6/succeed" -H 'Content-Type: application/json' -d '{"note":"补款成功"}' >/dev/null
check "$(exget "$exid6" .status)" "completed" "补款成功：换票完成"
newcode6=$(exget "$exid6" .new_ticket.ticket_code)
check "$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$newcode6\",\"performance_id\":2}" | jq -r .allowed)" "true" "新票可检入"
check "$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$tkt6\",\"performance_id\":1}" | jq -r .allowed)" "false" "旧票自转信用起已停用，旧码不可检入"
note "资金：信用 58元 + 补款 30元 = 新票 88元；信用购买仍按普通票原子留座与受理支付"

echo
echo "================================================================"
echo "场景7 恢复旧票（须旧座仍空）与信用退现金"
echo "================================================================"
read -r oid7 tkt7 <<< "$(buy_paid 1 30 "恢复观众")"   # 场次1 D6
ex7=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt7\",\"mode\":\"credit\",\"accept_terms\":true}")
exid7=$(echo "$ex7" | jq -r .id)
curl -s -X POST "$B/exchanges/$exid7/revert" >/dev/null
check "$(exget "$exid7" .status)" "reverted" "旧座仍空：恢复旧票并重新占用"
check "$(seat_status 1 30)" "sold" "旧座 D6 已重新占用"
check "$(curl -s -X POST "$B/checkin/scan" -H 'Content-Type: application/json' -d "{\"ticket_code\":\"$tkt7\",\"performance_id\":1}" | jq -r .allowed)" "true" "恢复后旧票可正常检入"

read -r oid8 tkt8 <<< "$(buy_paid 1 31 "退信用观众")"   # 场次1 D7
ex8=$(curl -s -X POST "$B/exchanges" -H 'Content-Type: application/json' \
  -d "{\"ticket_code\":\"$tkt8\",\"mode\":\"credit\",\"accept_terms\":true}")
exid8=$(echo "$ex8" | jq -r .id)
buy_paid 1 31 "后来者" >/dev/null   # 旧座 D7 被后来购买者买走
code=$(curl -s -o /tmp/r.json -w "%{http_code}" -X POST "$B/exchanges/$exid8/revert")
check "$code" "409" "旧座已被买走：不能从后来购买者手里取回"
check "$(exget "$exid8" .credit.remaining_cents)" "5800" "恢复失败但信用保留"
crid8=$(exget "$exid8" .credit.id)
curl -s -X POST "$B/exchanges/credits/$crid8/refund" >/dev/null
check "$(exget "$exid8" .status)" "closed_refunded" "信用退现金：办理关闭"
check "$(curl -s "$B/payments/refunds" | jq "[.[]|select(.order_id==$oid8)]|length")" "1" "信用兑现登记退款待办 58元（独立跟踪）"
note "资金：信用 58元 -> 退款待办 58元；票资格：旧票停用，观众持退款，不无票无款"

echo
echo "通过 $pass 项，失败 $fail 项"
exit $fail
