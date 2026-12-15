-- Before test mode: expect 93 rows, 28 null images, 65 images, no discounted prices.
SELECT count(*) AS items,count(*) FILTER (WHERE image_link IS NULL) AS null_images,
 count(*) FILTER (WHERE discounted_price IS NOT NULL) AS discounted FROM public.chai_menu;
SELECT category,count(*) FROM public.chai_menu GROUP BY category ORDER BY min(id);
-- Each of the following should return zero rows.
SELECT id,title FROM public.chai_menu WHERE coalesce(trim(title),'')='' OR coalesce(trim(category),'')=''
 OR price IS NULL OR price<=0 OR currency <> 'GBP'
 OR (image_link IS NOT NULL AND image_link NOT LIKE 'https://ordelo-restaurants.s3.eu-west-2.amazonaws.com/chai_menu/%');
SELECT sku,count(*) FROM public.chai_menu GROUP BY sku HAVING sku IS NULL OR count(*)>1;
SELECT id,count(*) FROM public.chai_menu GROUP BY id HAVING count(*)>1;
SELECT id FROM public.chai_menu WHERE addons IS NOT NULL AND jsonb_typeof(addons) <> 'object';
SELECT m.id,s.key FROM public.chai_menu m CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(m.addons)='object' THEN m.addons ELSE '{}'::jsonb END) s
WHERE jsonb_typeof(s.value)<>'object' OR jsonb_typeof(s.value->'required') IS DISTINCT FROM 'boolean'
 OR jsonb_typeof(s.value->'allow_multiple') IS DISTINCT FROM 'boolean'
 OR jsonb_typeof(s.value->'options') IS DISTINCT FROM 'array';
