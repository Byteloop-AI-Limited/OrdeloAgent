-- Worked example: CRDO is already live. Review the launch gates in docs/onboarding-web-only-restaurant.md:
-- test orders, payment and payout mapping, rider coverage, admin alerts, menu and discount audit.
-- Review regular memberships with admin_memberships('CRDO'); live refuses no_members.
-- Review the confirmation timeout separately. Obtain approval before changing mode.
-- python -m ordelo_env plan --to live CRDO
-- python -m ordelo_env apply --to live CRDO
SELECT rest_ref, mode FROM public.restaurant_master WHERE rest_ref = 'CRDO';
SELECT config_key, config_value FROM public.ordelo_config WHERE left(config_key, 5) = 'CRDO_' ORDER BY config_key;
SELECT count(*) AS menu_items FROM public.crdo_menu;
