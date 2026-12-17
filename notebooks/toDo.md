## ordelo-agg

### Go live
1. Thorough testing
2. Prepare for launch - webhow
3. Call Vinay

## investigate all the release gates

## Restaurant checklist
### the agent itself says the correct code, this is leaky
### review the opening and closing hrs
### Review admins are onboarded and are linked
### Check the commission rate are correct

## debug_thread - https://rider-agent-test.ordelo.app/thread-hooks/debug-state-by-thread?thread_id=ORDELO_WA-070a4304-8d61-406e-8f17-177d02fac83d - debug thread not working
cust_rest_map

## Hi, 10hith! Tap Open menu.
Linked orders get updates here. Reply STOP to opt out.
The welcome message needs to be changed as part of golive
web_enbaled, web_hold, whatsapp msgs, ordering_page. 

## cookie consent to be introduced on the town, ttl, use of cache, etc. - Frontend change.
## Make the input of postcode really obvious

## Check of turning off the restaurant on the rest_admin actually works

## the 'Press Send in WhatsApp. Ordelo replies with a 6-digit code: enter it here.' option in web, failed to send the code, after
![alt text](image.png) 
## new, admins_bkp column in restaurant_master table, that can be use for the 'switch_'

## Rider agent tuneup - The customer confirmation code 39 is accepted. The delivery is now completed. Thank you for your work! If you need to close the job or have any other requests, just let me know.

## ordelo-agg agent tuneup - the cust confirmation code not sent int he WA msg. Thank the user for choosing to order with Ordelo
## rest-admin confimration, needs 2 clicks to record the pickup time. so the msg goes out twice 

## Rider msg and self awareness, when asked how to get there after getting customer's address, it says 'I have sent you the dropoff location details via WhatsApp, please use...'

## Web collection, collection commission not set
2026-10-09 11:16:48.042 | WARNING  | utils_common.order_management.food_order_pymodel:update_takeaway_financials_in_db:321 - collection_commission not set for %s, defaulting to 0

## Test checkpoint
On no driver found, retain_thread should be set to False:
SFCS-0cd2215c-4501-4c82-baed-f7a8c1660f8d

Users ignore waiting for marketing consent, at this point, retain_thread should be set to False. 
SFCS-719e2da9-d19b-4e96-86a9-c19971ee2fb9
SFCS-efb54f9a-69dc-4234-895f-41b4b3c40388

// Need to check why the thread is not closing
SFCS-7c8471ba-f4e2-49b2-bd9d-10a12c21b037

Callback update of pickup time should not be sent to drive if the
order has been picked up. (rider ageent change)

This doesnt close the thread, need to check why.
SFCS-f4eb506b-aa1b-4f2a-a92c-0aa029fffa1d

Need to deploy latest changes on dev; Create fake order, need to capture dispatch webhook response.
SFCS-719e2da9-d19b-4e96-86a9-c19971ee2fb9 - thread is active
To revisit, you can:

Ask me to "show the P7 TODO list" or "load the P7 checkpoint memory"
Reference the checkpoint by memory ID or tag when resuming
Current status: 5 of 7 tasks completed. One test failing (test_send_product_sections in test_p7_wa_senders.py).

## features
1. Stripe MCP
2. WA mcp


## Get the latest checkpoint for a thread
-- SELECT
    thread_id,
    checkpoint_id,
    checkpoint -> 'channel_values' AS state
FROM checkpoints
WHERE thread_id = 'SFCS-9c0d987a-c772-4439-8511-a011344ceb65'
  AND checkpoint_ns = ''
ORDER BY checkpoint_id DESC
LIMIT 1;

<!-- utils_common/thread_management/thread_mgmnt_ddl.sql (get_stale_active_threads) -->

### Investigate this trace:
 await debug_thread('ORDELO-ee723178-5eb3-4d6b-a171-1f7c2d1e80e2')
  {'ToolMessage': {'content': 'Order number not found in state.',
    'additional_kwargs': {}}},
  {'AIMessage': {'content': '', 'additional_kwargs': {'refusal': None}}},
  {'HumanMessage': {'content': 'call `tool notify_food_ready_for_pickup`. Rider should hurry to Elai Salisbury to pickup the food.',
    'additional_kwargs': {}}},
  {'AIMessage': {'content': '/dontRespond: Link to enable the live location tracking is sent to you.',
    'additional_kwargs': {}}},
  {'ToolMessage': {'content': 'Link to enable the live location tracking is sent to you.',
    'additional_kwargs': {}}},
  {'AIMessage': {'content': 'Thank you, Abubakar. The restaurant confirmation code has been verified successfully. Please proceed to deliver the order to the customer.\n\nI will resend the live tracking link to ensure your tracking is active.',
    'additional_kwargs': {'refusal': None}}},



## Riders:
Create the WA group for riders
Add supporting materials and guides
Send videos tutorials


- Reset thread uses sget functions, need to change it. 
- Issue the admin notifications as soon as the payment is complete
- on payment successfull - update FoodOrder to status from requires_payment
- When rider declines an already accepted job, before collecting the food, Ask for confirmation. Upon confirmation, cleanup so dispatches are resumed. Clean up inflight, update order status to available.

## Delivery flow - Agent
- Remove the init_ordelo_graph, work on the setup node and add get_journey_instructions

## Location
- Write a script to get the distance travelled

## Scheduled delivery events
- Create a new route for these events
- Events include
    - location not enabled for inflight deliveries
    - Riders not moved for a while
    - inflight not completed for over 45 mins
    - order not ready for pick up even after the pickup time


## Delivery and Dispatch:
- The dispatches are being sent even after the job has been accepted - Debug + notify missed dispatches should be tested as well. 
- Change restaurant_master city to town (change in create_delivery_detail)

## rider_registration
- build logic to populate rider_master table from rider_registration table

## Pricing service
- Is the distance calculated based on the vehicle type?
- Increase the coverage limit


## Agent enhancements
When a random message to WhatsApp, send standard message if no active thread.
    Look at thread

## How to indentify the deliveries that failed?
To consider cases where the rider did not deliver the order at all, or did not deliver within a certain time frame.
- Create a notification for dispatches that have been open for too long. It could be based on the pickup time and the distance. 
- How should it be handled? Reachout to rider on whatsapp and prompt a call from restaurant. What is the handoff scenario?


# OpenAI - self heal incase of error - really need a fix for this
openai.BadRequestError: Error code: 400 - {'error': {'message': "An assistant message with 'tool_calls' must be followed by tool messages responding to each 'tool_call_id'. The following tool_call_ids did not have response messages: call_uJLw6MLx47cav5Vo6gq697O1", 'type': 'invalid_request_error', 'param': 'messages.[6].role', 'code': None}}
Link 
Handle this error gracefully, should happen in the agent_node/agent.invoke
openai.BadRequestError: Error code: 400 - {'error': {'message': "An assistant message with 'tool_calls' must be followed by tool messages responding to each 'tool_call_id'. The following tool_call_ids did not have response messages: call_zIziR7YymjJFeTXAx7Gez7li, call_A6ZJbvmyp12FpDxIFu4r19GG", 'type': 'invalid_request_error', 'param': 'messages.[14].role', 'code': None}}


    # Send restaurant order confirmation to all admins
    admin_phones = restaurant_master.admins
    order_type = food_order.action
    for admin_phone in admin_phones:
        send_restaurant_order_confirmation(
            recipient=admin_phone,
            order_number=food_order.order_number,
            order_amount=order_amount,
            order_items=order_items_str,
            order_time=order_time_epoch,
            order_type=order_type,
        )
        logger.info(
            f"Restaurant confirmation request sent for order {food_order.order_number} to {admin_phone}"
        )


http://localhost:3000/restaurant/elas?thread_id=9d211c57-4f92-4066-9f5f-9ed4421c1b1d&minimum_order=0.0&distance=0.5&recipient=447448440754&order_type=takeaway


opening browser for antigravity:
DISPLAY=:0 google-chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-debug-session --no-first-run --no-default-browser-check {{URL}} > /dev/null 2>&1 &

## Allergens: structured column + menu-service field (deferred)
The storefront allergen legend ships frontend-only: it parses `Allergens: G, M.` at the end of the description. When allergens need to be queryable or editable, do P2–P4 of `plans/menu-allergen-legend-plan.md`:
- add `allergens text[]` (UK-14 keys + CHECK) to all 9 menu tables and the onboarding template;
- add `Allergens []string` to the menu-manager item DTO (`internal/domain/items.go`), with Go tests, then rebuild `function.zip` and upload it;
- backfill CHAI from the description and strip the suffix, only after the new frontend and API are both live.
