"""Order-level refund state shared by schema initialization paths."""

REFUND_STATUS_VALUES = "('none','pending','approved','rejected')"

# Retry interrupted MySQL DDL migrations safely. Existing initialized orders are
# not rewritten on every startup; an approved historical refund always wins.
REFUND_STATUS_BACKFILL = """UPDATE orders SET refund_status=(
    SELECT r.status FROM refunds r WHERE r.order_id=orders.id
    ORDER BY CASE WHEN r.status='approved' THEN 0 ELSE 1 END,r.id DESC LIMIT 1)
    WHERE refund_status='none' AND EXISTS (
        SELECT 1 FROM refunds r WHERE r.order_id=orders.id)"""
