-- One open ticket per order: a model that hands the same order over twice gets the same ticket back.
DELETE FROM shop_escalations later
USING shop_escalations earlier
WHERE later.order_id = earlier.order_id AND later.created_at > earlier.created_at;

ALTER TABLE shop_escalations ADD CONSTRAINT shop_escalations_order_id_key UNIQUE (order_id);
