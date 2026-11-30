-- Order counts, order values and Byteloop commission by month and overall.
-- Change the restaurant reference in settings to run this report for another restaurant.
-- As in the archived ELAS report, deliveries require a completed dispatch and
-- takeaway counts include every order status. The original ID exclusion is retained.
-- food_order.total_price is the food subtotal before delivery and other fees.
-- Byteloop commission rate (%) = 100 × (food value - restaurant cost) / food value.
-- Use the same orders with both values recorded for each period's calculation.
-- Example: £100 of food value and £85 of restaurant cost give £15 and 15%.

WITH settings AS (
    SELECT 'SFCS' AS rest_ref, '447448440754' AS excluded_id
),
restaurant_orders AS (
    SELECT s.order_number, s.dt AS order_date, 'delivery' AS order_type
    FROM public.delivery_summary AS s
    CROSS JOIN settings AS p
    WHERE s.rest_ref = p.rest_ref
      AND EXISTS (
          SELECT 1
          FROM public.delivery_dispatch AS d
          WHERE d.order_number = s.order_number
            AND d.status = 'completed'
            AND d.rider_id <> p.excluded_id
      )

    UNION ALL

    SELECT s.order_number, s.dt AS order_date, 'takeaway' AS order_type
    FROM public.takeaway_summary AS s
    CROSS JOIN settings AS p
    WHERE s.rest_ref = p.rest_ref
      AND s.customer_id <> p.excluded_id
),
order_values AS (
    SELECT
        date_trunc('month', r.order_date::timestamp)::date AS month_start,
        r.order_type,
        f.total_price::numeric AS food_value,
        f.rest_cost::numeric AS restaurant_cost,
        f.total_price::numeric - f.rest_cost::numeric AS byteloop_commission
    FROM restaurant_orders AS r
    LEFT JOIN public.food_order AS f ON f.order_number = r.order_number
),
period_totals AS (
    SELECT
        month_start,
        count(*) FILTER (WHERE order_type = 'delivery') AS completed_deliveries,
        count(*) FILTER (WHERE order_type = 'takeaway') AS takeaway_orders,
        sum(food_value) FILTER (WHERE order_type = 'delivery') AS total_delivery_value,
        avg(food_value) FILTER (WHERE order_type = 'delivery') AS avg_delivery_value,
        sum(byteloop_commission) FILTER (WHERE order_type = 'delivery') AS delivery_commission,
        sum(byteloop_commission) FILTER (WHERE order_type = 'takeaway') AS takeaway_commission,
        sum(food_value) FILTER (WHERE byteloop_commission IS NOT NULL) AS commission_food_value,
        sum(restaurant_cost) FILTER (WHERE byteloop_commission IS NOT NULL) AS commission_restaurant_cost,
        count(byteloop_commission) AS orders_with_commission_data
    FROM order_values
    GROUP BY GROUPING SETS ((month_start), ())
)
SELECT
    coalesce(to_char(month_start, 'YYYY-MM'), 'All time') AS period,
    completed_deliveries,
    takeaway_orders,
    total_delivery_value,
    avg_delivery_value,
    round(delivery_commission, 2) AS delivery_commission,
    round(takeaway_commission, 2) AS takeaway_commission,
    round(commission_food_value, 2) AS commission_food_value,
    round(commission_restaurant_cost, 2) AS commission_restaurant_cost,
    round(commission_food_value - commission_restaurant_cost, 2) AS total_byteloop_commission,
    round(
        100 * (commission_food_value - commission_restaurant_cost) / nullif(commission_food_value, 0),
        2
    ) AS byteloop_commission_pct,
    orders_with_commission_data
FROM period_totals
ORDER BY month_start NULLS LAST;
