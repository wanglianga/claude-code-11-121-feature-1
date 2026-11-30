import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import {
  CREDIT_STATUS_LABEL,
  EXCHANGE_MODE_LABEL,
  EXCHANGE_STATUS_LABEL,
  formatCents,
  formatTime,
  PAY_STATUS_LABEL,
  REFUND_STATUS_LABEL,
} from "../format";
import type {
  Credit,
  Eligibility,
  Exchange,
  Performance,
  Seat,
  Zone,
} from "../types";
import SeatMap from "../components/SeatMap";

interface Props {
  perfId: number;
  setPerfId: (id: number) => void;
  onClockTick: () => void;
}

export default function ExchangePage({ onClockTick }: Props) {
  const [perfs, setPerfs] = useState<Performance[]>([]);
  const [zones, setZones] = useState<Zone[]>([]);
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [credits, setCredits] = useState<Credit[]>([]);
  const [msg, setMsg] = useState("");
  const [err, setErr] = useState("");

  // 资格查询 + 发起表单
  const [code, setCode] = useState("");
  const [elig, setElig] = useState<Eligibility | null>(null);
  const [mode, setMode] = useState<"hold" | "credit">("hold");
  const [accept, setAccept] = useState(false);
  const [targetPerf, setTargetPerf] = useState<number>(0);
  const [targetSeat, setTargetSeat] = useState<number[]>([]);
  const [mapKey, setMapKey] = useState(0);

  // 信用购买选座
  const [buyFor, setBuyFor] = useState<number | null>(null);
  const [buyPerf, setBuyPerf] = useState<number>(0);
  const [buySeat, setBuySeat] = useState<number[]>([]);

  const load = useCallback(() => {
    api.listExchanges().then(setExchanges).catch(() => setExchanges([]));
    api.listCredits().then(setCredits).catch(() => setCredits([]));
  }, []);

  useEffect(() => {
    api.performances().then(setPerfs);
    api.zones().then(setZones);
  }, []);
  useEffect(load, [load]);

  const query = async () => {
    setErr("");
    setMsg("");
    setElig(null);
    if (!code.trim()) {
      setErr("请输入票码");
      return;
    }
    try {
      const e = await api.exchangeEligibility(code.trim());
      setElig(e);
      // 默认目标场次 = 第一场非原场次
      const other = perfs.find((p) => p.id !== e.performance_id);
      if (other) {
        setTargetPerf(other.id);
        setBuyPerf(other.id);
      }
    } catch (e: any) {
      setErr(e.message);
    }
  };

  const create = async () => {
    setErr("");
    setMsg("");
    if (!elig?.eligible) {
      setErr("请先查询并确认票资格");
      return;
    }
    try {
      const ex = await api.createExchange({
        ticket_code: elig.ticket_code,
        mode,
        accept_terms: accept,
        idempotency_key: `web-exchange-${elig.ticket_code}`,
        target_performance_id: mode === "hold" ? targetPerf : null,
        target_seat_id: mode === "hold" ? targetSeat[0] ?? null : null,
      });
      setMsg(
        `换票办理 ${ex.exchange_no} 已创建（${EXCHANGE_MODE_LABEL[ex.mode]}）：${ex.reason}`
      );
      setElig(null);
      setCode("");
      setTargetSeat([]);
      setAccept(false);
      load();
    } catch (e: any) {
      setErr(e.message);
      load();
    }
  };

  const run = async (fn: () => Promise<any>, ok: string) => {
    setErr("");
    setMsg("");
    try {
      await fn();
      if (ok) setMsg(ok); // ok 为空时保留 fn 内部设置的消息
      load();
      onClockTick();
    } catch (e: any) {
      setErr(e.message);
      load();
    }
  };

  const topup = (ex: Exchange) =>
    run(async () => {
      const r = await api.submitPayment(ex.new_order!.id, `exchange-${ex.id}-topup`);
      setMsg(
        `补款已受理，凭据 ${r.payment_no}（金额 ${formatCents(r.amount_cents)}）。` +
          `可在下方凭据行推进结果，成功即自动完成换票；通知丢失可凭幂等键 exchange-${ex.id}-topup 查询。`
      );
    }, "");

  const buy = async (ex: Exchange) => {
    if (!buySeat[0]) {
      setErr("请先在座图选择目标座位");
      return;
    }
    await run(async () => {
      const r = await api.purchaseWithCredit(ex.id, buyPerf, buySeat[0]);
      setMsg(
        r.status === "completed"
          ? `信用全额抵扣，新票 ${r.new_ticket?.ticket_code} 已生效`
          : `已原子留座并抵扣信用，待补差额 ${formatCents(r.new_order?.amount_cents ?? 0)}`
      );
    }, "");
    setBuyFor(null);
    setBuySeat([]);
  };

  const exCard = (ex: Exchange) => {
    const active = ["awaiting_payment", "credit_issued", "purchasing"].includes(ex.status);
    return (
      <div className="card" key={ex.id} style={{ borderLeft: "4px solid var(--accent)" }}>
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <strong>{ex.exchange_no}</strong>{" "}
            <span className="tag">{EXCHANGE_MODE_LABEL[ex.mode]}</span>{" "}
            <span className={"pill " + (ex.status === "completed" ? "paid" : active ? "paying" : "canceled")}>
              {EXCHANGE_STATUS_LABEL[ex.status] ?? ex.status}
            </span>
          </div>
          {ex.diff_cents !== null && (
            <strong>
              {ex.diff_cents > 0
                ? `待补差额 ${formatCents(ex.diff_cents)}`
                : ex.diff_cents < 0
                ? `待退差额 ${formatCents(-ex.diff_cents)}`
                : "无差额"}
            </strong>
          )}
        </div>

        <table style={{ marginTop: 8 }}>
          <tbody>
            <tr>
              <td style={{ width: 90 }}>旧票</td>
              <td>
                <span className="ticket-code">{ex.old.ticket_code}</span>{" "}
                {ex.old.performance_title} · {ex.old.seat} · {formatCents(ex.old.price_cents)}
                {" · "}
                {ex.old.checked_in
                  ? "已检入"
                  : ex.old.revoked
                  ? "已停用（退出可用集合）"
                  : "仍有效（在可用集合，可检入）"}
              </td>
            </tr>
            {ex.target && (
              <tr>
                <td>新座</td>
                <td>
                  {ex.target.performance_title} · {ex.target.seat} ·{" "}
                  {formatCents(ex.target.price_cents ?? 0)}
                  {ex.new_order && (
                    <>
                      {" · "}新订单 {ex.new_order.order_no}（{ex.new_order.status}）
                    </>
                  )}
                  {ex.new_ticket && (
                    <>
                      {" · "}新票 <span className="ticket-code">{ex.new_ticket.ticket_code}</span>
                      {ex.new_ticket.revoked ? "（已停用）" : "（有效）"}
                    </>
                  )}
                </td>
              </tr>
            )}
            {ex.credit && (
              <tr>
                <td>信用</td>
                <td>
                  {ex.credit.credit_no}：面额 {formatCents(ex.credit.amount_cents)}，剩余{" "}
                  <b>{formatCents(ex.credit.remaining_cents)}</b>（
                  {CREDIT_STATUS_LABEL[ex.credit.status] ?? ex.credit.status}）
                </td>
              </tr>
            )}
            <tr>
              <td>说明</td>
              <td className="muted">{ex.reason || "—"}</td>
            </tr>
          </tbody>
        </table>

        {/* 操作区 */}
        <div className="row" style={{ marginTop: 8 }}>
          {ex.status === "awaiting_payment" && (ex.diff_cents ?? 0) > 0 && (
            <button className="btn ok" onClick={() => topup(ex)}>受理补款（差额）</button>
          )}
          {ex.status === "awaiting_payment" && (ex.diff_cents ?? 0) <= 0 && (
            <button className="btn ok" onClick={() => run(() => api.confirmExchange(ex.id), "已确认：原子停旧启新")}>
              确认生效（原子停旧启新）
            </button>
          )}
          {ex.status === "awaiting_payment" && (
            <button className="btn danger" onClick={() => run(() => api.cancelExchange(ex.id), "已取消：临占释放，旧票仍有效")}>
              取消换票
            </button>
          )}
          {ex.status === "credit_issued" && (
            <>
              <button className="btn ok" onClick={() => { setBuyFor(buyFor === ex.id ? null : ex.id); setBuySeat([]); }}>
                {buyFor === ex.id ? "收起选座" : "购买新座（用信用）"}
              </button>
              <button className="btn" onClick={() => run(() => api.revertExchange(ex.id), "已恢复旧票并重新占用旧座，信用收回")}>
                恢复旧票
              </button>
              <button className="btn ghost" onClick={() => run(() => api.refundCredit(ex.credit!.id), "信用已转退款待办（独立跟踪）")}>
                信用退现金
              </button>
            </>
          )}
          {ex.status === "purchasing" && (
            <>
              <button className="btn ok" onClick={() => topup(ex)}>受理补款（差额）</button>
              <button className="btn danger" onClick={() => run(() => api.cancelExchange(ex.id), "已撤销本次购买，信用保留")}>
                撤销本次购买
              </button>
            </>
          )}
        </div>

        {/* 信用购买选座 */}
        {buyFor === ex.id && ex.status === "credit_issued" && (
          <div style={{ marginTop: 10 }}>
            <div className="row">
              <label>目标场次</label>
              <select value={buyPerf} onChange={(e) => { setBuyPerf(Number(e.target.value)); setBuySeat([]); }}>
                {perfs.filter((p) => p.id !== ex.old.performance_id).map((p) => (
                  <option key={p.id} value={p.id}>{p.title}</option>
                ))}
              </select>
              <span className="tag">已选 {buySeat.length} 座</span>
              <button className="btn ok" onClick={() => buy(ex)}>确认购买（原子留座）</button>
            </div>
            <SeatMap
              perfId={buyPerf}
              zones={zones}
              selected={buySeat}
              onToggle={(s: Seat) => setBuySeat((prev) => (prev.includes(s.id) ? [] : [s.id]))}
              refreshKey={mapKey}
            />
          </div>
        )}

        {/* 支付凭据（补款） */}
        {ex.payments.length > 0 && (
          <table style={{ marginTop: 8 }}>
            <thead>
              <tr><th>补款凭据</th><th>金额</th><th>状态</th><th>操作</th></tr>
            </thead>
            <tbody>
              {ex.payments.map((r) => (
                <tr key={r.id}>
                  <td className="ticket-code">{r.payment_no}</td>
                  <td>{formatCents(r.amount_cents)}</td>
                  <td>{PAY_STATUS_LABEL[r.status] ?? r.status}</td>
                  <td>
                    <div className="row" style={{ gap: 4 }}>
                      {["accepted", "processing"].includes(r.status) && (
                        <>
                          <button className="btn ok" style={{ padding: "4px 8px" }}
                            onClick={() => run(() => api.receiptAction(r.payment_no, "succeed", "补款成功"), "补款成功，换票已生效")}>成功</button>
                          <button className="btn danger" style={{ padding: "4px 8px" }}
                            onClick={() => run(() => api.receiptAction(r.payment_no, "fail", "补款失败"), "补款失败")}>失败</button>
                          <button className="btn ghost" style={{ padding: "4px 8px" }}
                            onClick={() => run(() => api.receiptAction(r.payment_no, "cancel", "补款撤销"), "补款已撤销")}>撤销</button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {/* 退款待办 */}
        {ex.refund_tasks.length > 0 && (
          <table style={{ marginTop: 8 }}>
            <thead>
              <tr><th>退款待办</th><th>金额</th><th>原因</th><th>状态</th><th>操作</th></tr>
            </thead>
            <tbody>
              {ex.refund_tasks.map((t) => (
                <tr key={t.id}>
                  <td>#{t.id}</td>
                  <td>{formatCents(t.amount_cents)}</td>
                  <td>{t.reason}</td>
                  <td>{REFUND_STATUS_LABEL[t.status] ?? t.status}</td>
                  <td>
                    {t.status !== "done" && (
                      <div className="row" style={{ gap: 4 }}>
                        <button className="btn ok" style={{ padding: "4px 8px" }}
                          onClick={() => run(() => api.processRefund(t.id), "退款已办理")}>办理退款</button>
                        <button className="btn danger" style={{ padding: "4px 8px" }}
                          onClick={() => run(() => api.processRefund(t.id, true), "已模拟退款渠道失败（可重试）")}>模拟失败</button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        <div className="muted" style={{ marginTop: 6 }}>
          发起 {formatTime(ex.created_at)}
          {ex.closed_at && <> · 关闭 {formatTime(ex.closed_at)}</>}
        </div>
      </div>
    );
  };

  return (
    <div>
      <div className="card">
        <h2>换票办理 · 票资格查询</h2>
        <div className="row">
          <input
            value={code}
            placeholder="输入旧票票码（如 SEEDTKT00010001）"
            style={{ flex: 1, minWidth: 260 }}
            onChange={(e) => setCode(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && query()}
          />
          <button className="btn" onClick={query}>查询资格</button>
        </div>
        <p className="muted" style={{ marginBottom: 0 }}>
          仅<b>已支付、未检入、未退款</b>的票可进入换票办理；一张票同时只允许一个进行中的办理。
        </p>
        {elig && (
          <div className={elig.eligible ? "success" : "error"} style={{ marginTop: 10 }}>
            <div>
              <b>{elig.ticket_code}</b>
              {elig.performance_title && (
                <> · {elig.performance_title} · {elig.seat} · {formatCents(elig.unit_price_cents ?? 0)}</>
              )}
              {" — "}{elig.reason}
            </div>
          </div>
        )}
      </div>

      {elig?.eligible && elig.terms && (
        <div className="card">
          <h2>选择换票路线（合同已明示两种保障边界）</h2>
          <div className="rec-grid">
            {(["hold", "credit"] as const).map((m) => (
              <div
                key={m}
                className="rec-item"
                style={mode === m ? { borderColor: "var(--accent)", background: "#1e293b" } : {}}
                onClick={() => setMode(m)}
              >
                <strong>{m === "hold" ? "① 保留原票等待" : "② 先转可退信用"}</strong>
                <div className="metric" style={{ whiteSpace: "normal" }}>{elig.terms![m]}</div>
              </div>
            ))}
          </div>
          <label className="row" style={{ marginTop: 10 }}>
            <input type="checkbox" checked={accept} onChange={(e) => setAccept(e.target.checked)} />
            <span>观众已知晓并接受上述两种保障边界（合同条款）</span>
          </label>

          {mode === "hold" && (
            <div style={{ marginTop: 10 }}>
              <div className="row">
                <label>目标场次</label>
                <select value={targetPerf} onChange={(e) => { setTargetPerf(Number(e.target.value)); setTargetSeat([]); }}>
                  {perfs.filter((p) => p.id !== elig.performance_id).map((p) => (
                    <option key={p.id} value={p.id}>{p.title}</option>
                  ))}
                </select>
                <span className="tag">已选 {targetSeat.length} 座</span>
                <button className="btn ghost" onClick={() => setMapKey((k) => k + 1)}>刷新座图</button>
              </div>
              <SeatMap
                perfId={targetPerf}
                zones={zones}
                selected={targetSeat}
                onToggle={(s: Seat) => setTargetSeat((prev) => (prev.includes(s.id) ? [] : [s.id]))}
                refreshKey={mapKey}
              />
            </div>
          )}

          <div className="row" style={{ marginTop: 12 }}>
            <button className="btn ok" onClick={create} disabled={!accept}>
              发起换票（{EXCHANGE_MODE_LABEL[mode]}）
            </button>
            {mode === "hold" && targetSeat.length === 0 && (
              <span className="muted">请先在座图点选 1 个目标座位</span>
            )}
          </div>
        </div>
      )}

      {msg && <div className="card success">{msg}</div>}
      {err && <div className="card error">{err}</div>}

      <div className="card">
        <h2>
          换票办理单
          <button className="btn ghost" style={{ marginLeft: 10, padding: "4px 10px" }} onClick={load}>刷新</button>
        </h2>
        <p className="muted">
          显式呈现当前可用票、临占与信用：旧票是否在可用集合、新座临占状态、信用余额与去向。
        </p>
      </div>
      {exchanges.length === 0 && <div className="card muted">暂无换票办理。</div>}
      {exchanges.map(exCard)}

      <div className="card">
        <h2>可退信用（可购票抵扣或退现金）</h2>
        <table>
          <thead>
            <tr><th>信用号</th><th>归属</th><th>面额</th><th>剩余</th><th>状态</th></tr>
          </thead>
          <tbody>
            {credits.map((c) => (
              <tr key={c.id}>
                <td className="ticket-code">{c.credit_no}</td>
                <td>{c.customer_name}</td>
                <td>{formatCents(c.amount_cents)}</td>
                <td>{formatCents(c.remaining_cents)}</td>
                <td>{CREDIT_STATUS_LABEL[c.status] ?? c.status}</td>
              </tr>
            ))}
            {credits.length === 0 && (
              <tr><td colSpan={5} className="muted">暂无信用</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
