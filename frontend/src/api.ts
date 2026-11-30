import type {
  Attendance,
  CheckInResult,
  Credit,
  Eligibility,
  Exchange,
  Order,
  PaymentReceipt,
  Performance,
  RecommendResult,
  Seat,
  Zone,
} from "./types";

const BASE = "/api";

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(BASE + path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const text = await res.text();
  const data = text ? JSON.parse(text) : null;
  if (!res.ok) {
    throw new Error(data?.detail ?? `请求失败 ${res.status}`);
  }
  return data as T;
}

export const api = {
  zones: () => request<Zone[]>("/zones"),
  performances: () => request<Performance[]>("/performances"),

  seatMap: (perfId: number) =>
    request<{ performance_id: number; seats: Seat[] }>(
      `/performances/${perfId}/seatmap`
    ),

  recommend: (
    perfId: number,
    partySize: number,
    zoneCode: string | null
  ) => {
    const params = new URLSearchParams({ party_size: String(partySize) });
    if (zoneCode) params.set("zone_code", zoneCode);
    return request<RecommendResult>(
      `/performances/${perfId}/recommend?${params.toString()}`
    );
  },

  hold: (performance_id: number, seat_ids: number[], customer_name: string) =>
    request<Order>("/orders/hold", {
      method: "POST",
      body: JSON.stringify({ performance_id, seat_ids, customer_name }),
    }),

  listOrders: (perfId?: number) =>
    request<Order[]>(
      "/orders" + (perfId ? `?performance_id=${perfId}` : "")
    ),
  getOrder: (id: number) => request<Order>(`/orders/${id}`),
  cancelOrder: (id: number) =>
    request<Order>(`/orders/${id}/cancel`, { method: "POST" }),

  submitPayment: (order_id: number, idempotency_key?: string) =>
    request<PaymentReceipt>("/payments/submit", {
      method: "POST",
      body: JSON.stringify({ order_id, idempotency_key: idempotency_key || null }),
    }),
  listReceipts: (orderId?: number) =>
    request<PaymentReceipt[]>(
      "/payments/receipts" + (orderId ? `?order_id=${orderId}` : "")
    ),
  receiptAction: (paymentNo: string, action: string, note?: string) =>
    request<PaymentReceipt>(
      `/payments/receipts/${paymentNo}/${action}`,
      { method: "POST", body: JSON.stringify({ note: note ?? null }) }
    ),
  findByIdempotency: (key: string) =>
    request<PaymentReceipt>(`/payments/idempotency/${encodeURIComponent(key)}`),
  listRefunds: () => request<any[]>("/payments/refunds"),
  processRefund: (id: number, simulateFail = false) =>
    request<any>(`/payments/refunds/${id}/process`, {
      method: "POST",
      body: JSON.stringify({ simulate_fail: simulateFail }),
    }),

  // ---- 换票办理 ----
  exchangeEligibility: (ticketCode: string) =>
    request<Eligibility>(`/exchanges/eligibility/${encodeURIComponent(ticketCode)}`),
  createExchange: (body: {
    ticket_code: string;
    mode: "hold" | "credit";
    accept_terms: boolean;
    idempotency_key?: string | null;
    target_performance_id?: number | null;
    target_seat_id?: number | null;
  }) => request<Exchange>("/exchanges", { method: "POST", body: JSON.stringify(body) }),
  listExchanges: () => request<Exchange[]>("/exchanges"),
  getExchange: (id: number) => request<Exchange>(`/exchanges/${id}`),
  confirmExchange: (id: number) =>
    request<Exchange>(`/exchanges/${id}/confirm`, { method: "POST" }),
  cancelExchange: (id: number) =>
    request<Exchange>(`/exchanges/${id}/cancel`, { method: "POST" }),
  purchaseWithCredit: (id: number, target_performance_id: number, target_seat_id: number) =>
    request<Exchange>(`/exchanges/${id}/purchase`, {
      method: "POST",
      body: JSON.stringify({ target_performance_id, target_seat_id }),
    }),
  revertExchange: (id: number) =>
    request<Exchange>(`/exchanges/${id}/revert`, { method: "POST" }),
  refundCredit: (creditId: number) =>
    request<Exchange>(`/exchanges/credits/${creditId}/refund`, { method: "POST" }),
  listCredits: () => request<Credit[]>("/exchanges/credits"),

  scan: (ticket_code: string, performance_id: number, gate: string) =>
    request<CheckInResult>("/checkin/scan", {
      method: "POST",
      body: JSON.stringify({ ticket_code, performance_id, gate }),
    }),
  attendance: (perfId: number) =>
    request<Attendance>(`/checkin/attendance/${perfId}`),

  clock: () => request<{ now: string; frozen: boolean }>("/clock"),
  advanceClock: (minutes: number) =>
    request<{ now: string }>("/clock/advance", {
      method: "POST",
      body: JSON.stringify({ minutes }),
    }),
  resetClock: () =>
    request<{ now: string }>("/clock/reset", { method: "POST" }),
};
