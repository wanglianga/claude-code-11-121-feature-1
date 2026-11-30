export type SeatStatus =
  | "blocked"
  | "available"
  | "held"
  | "paying"
  | "sold";

export interface Seat {
  id: number;
  row: string;
  col: number;
  aisle_before: boolean;
  blocked: boolean;
  seat_identity: number;
  zone_id: number | null;
  zone_code: string | null;
  zone_name: string | null;
  price_cents: number | null;
  status: SeatStatus;
  order_id: number | null;
}

export interface Zone {
  id: number;
  code: string;
  name: string;
  price_cents: number;
  color: string;
}

export interface Performance {
  id: number;
  title: string;
  show_time: string;
}

export interface Recommendation {
  row: string;
  row_rank: number;
  cols: number[];
  seat_ids: number[];
  zone_code: string;
  price_cents: number;
  total_cents: number;
  center_deviation: number;
  window_center: number;
}

export interface RecommendResult {
  performance_id: number;
  party_size: number;
  front_first: Recommendation[];
  center_first: Recommendation[];
}

export interface OrderTicket {
  id: number;
  ticket_code: string;
  seat_id: number;
  revoked: boolean;
  checked_in: boolean;
  checked_at: string | null;
}

export interface OrderItem {
  seat_id: number;
  row: string | null;
  col: number | null;
  zone_id: number;
  zone_code: string | null;
  unit_price_cents: number;
  active: boolean;
}

export interface RefundTask {
  id: number;
  amount_cents: number;
  status: string;
  reason: string;
}

export interface Order {
  id: number;
  order_no: string;
  customer_name: string;
  performance_id: number;
  amount_cents: number;
  status: string;
  created_at: string | null;
  hold_expires_at: string | null;
  paid_at: string | null;
  canceled_at: string | null;
  items: OrderItem[];
  tickets: OrderTicket[];
  refund_tasks: RefundTask[];
}

export interface PaymentReceipt {
  id: number;
  payment_no: string;
  order_id: number;
  amount_cents: number;
  status: string;
  idempotency_key: string | null;
  note: string | null;
  created_at: string | null;
  processed_at: string | null;
}

export interface CheckInResult {
  allowed: boolean;
  already_checked: boolean;
  reason: string;
  ticket_code?: string;
  performance_title?: string;
  seat?: string;
  order_id?: number;
  checked_at?: string;
  gate?: string;
}

export interface AttendanceOrder {
  order_id: number;
  order_no: string;
  customer_name: string;
  valid_ticket_count: number;
  checked_count: number;
  arrival_status: string;
  tickets: {
    ticket_code: string;
    seat_id: number;
    checked_in: boolean;
    checked_at: string | null;
  }[];
}

export interface Attendance {
  performance_id: number;
  total_valid_tickets: number;
  total_checked: number;
  orders: AttendanceOrder[];
}

export interface Eligibility {
  eligible: boolean;
  reason: string;
  ticket_code: string;
  ticket_id?: number;
  order_no?: string;
  order_status?: string;
  customer_name?: string;
  performance_id?: number;
  performance_title?: string;
  seat?: string;
  seat_id?: number;
  unit_price_cents?: number;
  revoked?: boolean;
  checked_in?: boolean;
  terms?: { hold: string; credit: string };
}

export interface ExchangeOld {
  ticket_code: string;
  order_no: string;
  performance_id: number;
  performance_title: string;
  seat: string;
  price_cents: number;
  revoked: boolean;
  checked_in: boolean;
}

export interface ExchangeTarget {
  performance_id: number;
  performance_title: string;
  seat_id: number;
  seat: string;
  price_cents: number;
}

export interface ExchangeCredit {
  id: number;
  credit_no: string;
  amount_cents: number;
  remaining_cents: number;
  status: string;
}

export interface Exchange {
  id: number;
  exchange_no: string;
  mode: "hold" | "credit";
  status: string;
  reason: string;
  terms: string;
  old: ExchangeOld;
  target: ExchangeTarget | null;
  diff_cents: number | null;
  credit_applied_cents: number;
  new_order: {
    id: number;
    order_no: string;
    status: string;
    amount_cents: number;
  } | null;
  new_ticket: { ticket_code: string; revoked: boolean } | null;
  credit: ExchangeCredit | null;
  payments: PaymentReceipt[];
  refund_tasks: {
    id: number;
    order_id: number;
    amount_cents: number;
    status: string;
    reason: string;
  }[];
  created_at: string | null;
  closed_at: string | null;
}

export interface Credit {
  id: number;
  credit_no: string;
  customer_name: string;
  exchange_id: number | null;
  amount_cents: number;
  remaining_cents: number;
  status: string;
  created_at: string | null;
}
