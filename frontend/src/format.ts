export function formatCents(cents: number): string {
  return `¥${(cents / 100).toFixed(2)}`;
}

export function formatTime(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString("zh-CN", { hour12: false });
}

export const STATUS_LABEL: Record<string, string> = {
  created: "已留座",
  paying: "支付中",
  paid: "已支付",
  refunded: "已退款",
  canceled: "已取消",
  expired: "留座超时",
  failed: "支付失败",
};

export const PAY_STATUS_LABEL: Record<string, string> = {
  accepted: "已受理",
  processing: "支付中",
  succeeded: "成功",
  failed: "失败",
  canceled: "已撤销",
};

export const ARRIVAL_LABEL: Record<string, string> = {
  not_arrived: "未到场",
  partial: "部分到场",
  all_arrived: "全部到齐",
  no_valid_ticket: "无有效票",
};

export const EXCHANGE_STATUS_LABEL: Record<string, string> = {
  awaiting_payment: "待差额确认（已临占新座）",
  credit_issued: "信用已立（待购新座）",
  purchasing: "购买中（待补差额）",
  completed: "已完成（新票生效）",
  canceled: "已取消/终止",
  reverted: "已恢复旧票",
  closed_refunded: "信用已退（关闭）",
};

export const EXCHANGE_MODE_LABEL: Record<string, string> = {
  hold: "保留原票等待",
  credit: "先转可退信用",
};

export const CREDIT_STATUS_LABEL: Record<string, string> = {
  available: "可用",
  exhausted: "已用完",
  refunded: "已退现金",
  revoked: "已收回",
};

export const REFUND_STATUS_LABEL: Record<string, string> = {
  pending: "待办理",
  done: "已退款",
  failed: "退款失败（可重试）",
};
