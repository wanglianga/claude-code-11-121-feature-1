import type {
  Attendance,
  CheckInResult,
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
  processRefund: (id: number) =>
    request<any>(`/payments/refunds/${id}/process`, { method: "POST" }),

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
