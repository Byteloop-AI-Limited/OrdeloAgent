WITH test_orders AS (
  SELECT DISTINCT fo.order_number
  FROM order_item oi
  JOIN food_order fo ON fo.order_id = oi.order_id
  WHERE oi.product_name = 'TEST3100'
)
SELECT 'delivery' AS type, ds.rest_ref, count(*) AS orders
FROM delivery_summary ds
JOIN test_orders t ON t.order_number = ds.order_number::text
GROUP BY ds.rest_ref
UNION ALL
SELECT 'takeaway', ts.rest_ref, count(*)
FROM takeaway_summary ts
JOIN test_orders t ON t.order_number = ts.order_number::text
GROUP BY ts.rest_ref
ORDER BY 1, 2;


WITH test_orders AS (
  SELECT DISTINCT fo.order_number
  FROM order_item oi
  JOIN food_order fo ON fo.order_id = oi.order_id
  WHERE oi.product_name = 'TEST3100'
),
del_delivery AS (
  DELETE FROM delivery_summary ds
  USING test_orders t
  WHERE ds.order_number::text = t.order_number
  RETURNING ds.order_number
),
del_takeaway AS (
  DELETE FROM takeaway_summary ts
  USING test_orders t
  WHERE ts.order_number::text = t.order_number
  RETURNING ts.order_number
)
SELECT (SELECT count(*) FROM del_delivery) AS delivery_deleted,
       (SELECT count(*) FROM del_takeaway) AS takeaway_deleted;