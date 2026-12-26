# Discovery note: Dellivery NDR rescue pilot

## 1. Problem
About 18% of cash-on-delivery (COD) shipments fail on the first attempt (an NDR). Each return-to-origin (RTO) costs the brand INR 150 to 200 in two-way freight, and brands are leaving over RTO rates.

## 2. Users
| User | What they need |
|---|---|
| Customer | To fix a failed delivery quickly, in English, Hindi, Hinglish or Tamil |
| NDR desk (40 people, Gurugram) | To see every conversation and take over when needed |
| Head of Last-Mile Operations | Shipments rescued, and cost per rescued shipment |
| TMS engineering | Safe writes: no duplicate re-attempts, respect for the rate limit |
| Brands | Fewer returns, and no promises made in their name |

## 3. Today's process
1. A delivery attempt fails and the TMS records an NDR.
2. The desk calls customers from a spreadsheet.
3. About 35% of customers are reached, usually after the courier has marked the shipment for return.

## 4. Proposed process
1. Poll the TMS for open NDRs (its webhook can drop events).
2. Start a chat that matches the failure reason.
3. Collect one outcome: new slot, corrected address, switch to prepaid, or RTO.
4. Ask the customer to confirm, then write to the TMS with an idempotency key.
5. Send one reminder if there is no reply, then hand the chat to the desk.

## 5. Success metrics (4 weeks)
| Metric | Today | Target | Definition used |
|---|---|---|---|
| RTO rate, pilot brands | 31% | below 24% | Returned shipments / shipped |
| Re-attempt success | not given | above 70% | Delivered on re-attempt / re-attempts booked |
| Median time to resolve | not given | under 2 hours | First message to confirmed outcome |
| Time to first contact | not given | within 30 minutes | Failed attempt to first message |
| Cost per rescued shipment | not given | INR 10 or less | Running cost / rescued shipments |

"Rescued" in the console means a re-attempt, address change or prepaid switch was written to the TMS. It does not yet mean the parcel was delivered.

## 6. Scope
- Web chat in WhatsApp style, in four languages
- TMS polling and write-back: re-attempt, address (pincode checked first), prepaid, RTO, opt-out
- Re-attempts from today to 3 days ahead, no Sundays, morning, afternoon or evening
- Ops console with filters, conversation view, takeover and metrics
- Per-shipment timeline

## 7. Not in scope
- Real WhatsApp, SMS or voice delivery of the chat link
- Refunds, discounts or free delivery (never offered)
- Collecting payments (the TMS sends the payment link)
- Changes to courier routing or the courier app
- Arguing with a customer who says they did not order

## 8. Risks
| Risk | Handling |
|---|---|
| TMS returns 500s or loses a response after a successful write | Retries with the same idempotency key |
| Limit of 30 requests per minute | One shared limiter per key; a large backlog can miss the 30-minute target |
| Personal data reaching the AI provider or logs | Phones, pincodes and names are masked; addresses with a pincode are handled in code. **Open gap:** an address sent without a pincode can still reach the AI and logs |
| Customer opts out | Opt-out written to the TMS; the poller skips that customer |
| AI quota or outage | Simple "yes" replies handled in code; unclear chats go to the desk |
| Server restart | **Open gap:** open chats are held in memory and lost |
| Wrong understanding of a reply | Customer must confirm before anything is written |

## 9. Questions for the client
1. How will customers receive the chat link in production?
2. What are today's re-attempt success rate and time to resolve?
3. Does the TMS report final delivery, so true rescue rate can be measured?
4. Who on the desk handles handed-over chats, and in which hours?
