# Farhat Trade Partners (B2B portal)

Started 23 Nov 2026. Interview, mocks (phone, tablet, desktop centred like the
staff portals) and every decision agreed the same day; full list in the
claude.ai project doc "B2B partner programme". Sign-ups stay closed
(PARTNER_SIGNUPS_OPEN off, invite codes only) until the machines have run 90 days.

## be20a: accounts, applications, verification, approval
- [x] 1. `apps/partners`: Partner (area+code ID, status, shop, location, contacts,
         services from our catalogue, photo, logo, terms, consent) and PartnerRep
- [x] 2. IDs: MAD-K7Q2 from the town picked, random, never reused, shown MAD·K7Q2
- [x] 3. Codes: one check shared with app sign-in (accounts.check_code); primary
         contact and rep phone both confirmed before an application is taken
- [x] 4. The switch: PARTNER_SIGNUPS_OPEN, PARTNER_INVITE_CODES
- [x] 5. Apply API: validation, duplicates (number, name+area), history as a customer
- [x] 6. Owner line: card with the shop photo, Approve / Ask for more / Decline;
         "Ask" takes his next message as the question; approve makes the business
         customer and welcomes them with the ID and 10% off the first job
- [x] 7. Unanswered "Ask for more" closes after 14 days (daily task)
- [x] 8. Tests

## be20b: trade price, rewards, partner orders
- [x] 9. 6% off every job, server-side; 10% on the first job and one in every 20;
         never on a line already at its minimum charge; rewards replace, never stack
- [x] 10. Paystack fee as its own line, paid by the partner
- [x] 11. Partner orders through the storefront's own upload and pay; no customer code
          discount on top; paid orders become jobs for the partner's business
- [x] 12. Job: trade_partner, partner_reference (plain packaging, label, board tag)
- [x] 13. Rewards progress: wrap at 15, next 10% at every 20 (paid jobs of GHS 30+)
- [x] 14. Tests

## po: Print Octos screens (desktop centred max-w-6xl, tablet tabs, phone)
- [ ] 15. Apply (4 steps) and status; sign-in by code
- [ ] 16. Dashboard, new job, jobs, rewards, shop profile

## ow: octos-web
- [ ] 17. "Trade, plain packaging" tag and the packing label (partner ID, their
          reference, job number) on the board and at collection

## Verify
- [ ] 18. Full suite; screenshots at 1440, 1024 and 390; one end-to-end test order

## Review
(filled in when done)

---

# Front-desk jobs go straight to the attendants (Phase 1)

Started 14 Nov 2026. Design agreed 13 Nov (arrival modal mock), plan approved 14 Nov.

## Decisions
- Front-desk work = a job whose every line is an INSTANT-category service. Khofi's
  list (14 Nov) covers every INSTANT service: photocopies, document printing,
  scanning, lamination, binding, passport photos, envelopes, clear bags, flyers,
  certificates, Zeta paper, DL envelopes, typing, forms and filing. So no new
  catalogue flag: the category already says it. Add one only if an instant
  service ever needs the coordinator.
- Mixed orders (any PRODUCTION or DESIGN line) go to the coordinator whole.
- `Job.front_desk` is decided once, at conversion, never recomputed.
- Phase 1 = paid remote orders through `convert()` (Print Octos, Octos on WhatsApp).
  Phase 2 = walk-in leave-behinds, jobs staff record from a WhatsApp chat.
- Front-desk work path: RECEIVED -> IN_PRODUCTION -> DONE. No machine steps.
- Rights by the job, not the role: the attendant who took it may check, start,
  hold, resume and finish it. Nothing else, and never the money.
- First to "Take it" owns it (atomic). Re-alert at 5 min is on screen; the BM is
  told once at 10 min unclaimed, counted in opening hours.

## Backend
- [ ] 1. `Job`: front_desk, desk_taken_by, desk_taken_at, desk_escalated_at + migration
- [ ] 2. Status engine: front-desk work map, `_desk_may_move`, verify skips machine steps
- [ ] 3. `jobs/services/front_desk.py`: is_front_desk_work, route, queue, take, escalate
- [ ] 4. `convert()` routes; arrivals, board and suspended lists leave front-desk jobs out
- [ ] 5. API `jobs/api/desk_views.py`: queue, take, start (two checks), done, problem, resume
- [ ] 6. Escalation task + beat entry (every minute)
- [ ] 7. Tests `jobs/tests_front_desk.py`

## Frontend (octos-web)
- [ ] 8. Work tab: waiting / mine / held, check -> start -> done, problem
- [ ] 9. Arrival modal: full when idle, bar when busy, "Take it" only, sound, louder at 5 min

## Verify
- [ ] 10. Full test run; a real Print Octos test order for photocopies lands on the
          attendant, not the coordinator; a flyer + banner order still goes to the coordinator

## Review
(filled in when done)

---

# Pay at the counter (24 Nov 2026)

Customers who'd rather send the file on WhatsApp and pay when they collect. Octos
takes the order either way; nothing reaches the floor unless it's paid or agreed.

## Decisions (Khofi, 24 Nov 2026)
- Octos accepts "I'll pay at the counter" warmly; it never pushes the link again.
- Only front-desk work (every line instant). Anything for the coordinator still
  needs its deposit first.
- Printed ahead: a known customer (a customer record, which covers anyone who has
  paid us, or a chat at least a month old), never a no-show, total up to GHS 50.
- Everyone else: prepared (file checked, priced) and printed when they arrive.
- A 4-digit pickup code, never given twice (unique for ever; 5 digits once 4 run out).
- Not collected by close of the same day: onto the Waiting for collection shelf.
  Seven days on the shelf: Octos cancels it (not an employee), deletes the file and
  records the no-show, which ends printing ahead for that customer.
- Username chats can't order without a number, so they never reach this.

## Backend
- [x] 1. Job: status AWAITING_ARRIVAL ("Pays at counter"), counter_code (unique),
         print_ahead, arrived_at, shelved_at, no_show + migration;
         OnlineOrder status COUNTER + migration
- [x] 2. Status engine: AWAITING_ARRIVAL -> PENDING_PAYMENT | CANCELLED; axis moves leave it alone
- [x] 3. jobs/services/counter_orders.py: new_code, may_print_ahead, reserve(order),
         here(job), send_to_cashier(job), shelve_due, tidy (shelve + cancel)
- [x] 4. front_desk: queue keeps waiting counter jobs (even printed), leaves shelved ones
         out; escalation skips print-on-arrival jobs nobody has come for;
         finish tells a print-ahead customer it's ready with their code
- [x] 5. Octos: pay_at_counter tool + prompt; counter QR marks them here and says the code
- [x] 6. API: queue rows carry the counter details; shelf (search), here, cashier
- [x] 7. Beat: tidy every 15 minutes
- [x] 8. Tests: jobs/tests_counter_orders.py

## Frontend (octos-web, attendant Work tab)
- [x] 9. Badges (Pays at counter · coming about 5pm / Print on arrival · 4821 / Here now),
         Send to cashier, Waiting for collection shelf with code search, They're here

## Verify
- [x] 10. Full test run, build, screenshot of the Work tab

## Review (24 Nov 2026)
- Backend be21a: 25 tests in jobs/tests_counter_orders.py; full suite 1888, only the two
  known finance failures. Status AWAITING_ARRIVAL is left alone by axis moves, the cashier
  queue, day sheets and the attendant's Today (counted unpaid).
- Print-on-arrival work starts its 5- and 10-minute clocks when the customer arrives, not
  when Octos took it; it never alerts or escalates before then.
- Octos's replies are checked for the pickup code like prices and times (checker CODE).
- octos-web: Work tab checked on screen at desktop and phone width with sample jobs.

# Quote in the chat (25 Nov 2026)

Mock agreed: claude.ai Design "Quote in the chat". Staff build a quote beside
the chat and send it without leaving it, on the same foundations as Octos's
orders, so payment, the front desk, reminders and receipts work unchanged.

## Decisions
- Prices only from the engine (price_lines / ProformaEngine), never typed.
- Three ways: payment link (default), pay at the counter (pickup code),
  proforma PDF. Tick "Attach the quote as a PDF" (on by default) for the first two.
- Pay at the counter for staff follows Octos's rule (counter_orders.reserve:
  known customer, never a no-show, up to GHS 50 is printed ahead; otherwise on
  arrival). Khofi didn't change it; asked in the delivery note.
- Proformas are issued by the Octos account (the engine's roles), noting who asked.
- Sending a quote takes the chat over from Octos, like any staff reply.

## Backend (be21f)
- [x] 1. Fix: reserve() refused a DRAFT order, so Octos's pay_at_counter right
         after prepare_order failed ("no agreed order"). Accept an open DRAFT too.
- [x] 2. prepare_order(taken_by=user): notes say who quoted, chat marker unchanged
- [x] 3. Message.order (FK to OnlineOrder), migration
- [x] 4. services/quotes.py: services list, preview (lines, total, ready), send
- [x] 5. Quote PDF (jobs/pdf/quote_pdf.py), house style
- [x] 6. send_proforma(sent_by, asked_by) for staff
- [x] 7. API: GET quote/services/, POST <id>/quote/price/, POST <id>/quote/send/
- [x] 8. Serializer: quote card data (lines, total, status, code, ready)
- [x] 9. Tests

## Frontend (octos-web)
- [x] 10. QuotePanel.jsx: search a service, its spec fields, add-ons as chips,
          file from this chat, more lines, live price, ready time, three sends,
          PDF tick, customer details when a proforma needs them, Open in Proformas
- [x] 11. Inbox: Quote button by the paperclip (computer) and in "+" (phone);
          panel beside the chat, full screen on a phone; quote card in the thread

## Verify
- [x] 12. Full test run; build; screenshots of panel and card on computer and phone

## Review (25 Nov 2026)
- be21f backend: 15 new tests (tests_quotes); full suite run before delivery.
- The DRAFT fix matters beyond the panel: until now Octos's own "pay when I
  come" only worked if a payment link had gone out first.
- Quote PDF checked by eye (rendered to PNG): per-copy unit price, so
  quantity x unit price reads as the line total.
- Panel and card checked in a harness on a computer (1440, 1680) and an
  iPhone 13: the card widens on a phone so the order number and lines fit.
- be21d (video sends) was never pushed; its four files ride with be21f,
  because views.py carries both.

# Octos on the owner's line, week of 23 Nov (26 Nov 2026)

Assessed with Khofi from the line's export (Mon 23 to Thu 26). Agreed:
Monday's brief shows Saturday; area prices round to the nearest 50 pesewas;
sizes take decimals; the test job 05286 is cancelled (console); jobs get a
readable name in Octos and the reports, the full number kept everywhere it
must be.

## Backend (be21g)
- [x] 1. Stretched letters ("Thank youuu", "okkk") read as the plain word (brain._plain)
- [x] 2. Octos on his line: the price list (find_services, quote: the customer side's own)
- [x] 3. find_job: every line of the job (what, pages, sides, copies, price)
- [x] 4. Two quick messages, one answer: text waits 4s; a newer message answers both
- [x] 5. A reminder already settled on the line stays quiet
- [x] 6. Prompt: check a job number before it goes in a draft; call jobs by name
- [x] 7. Readable job names: jobs/services/job_names.py ("Kwabena's banner (#5286)");
         in boss look-ups, the job card, slipping alerts, discount cards, reports;
         checker holds a "#5286"/"job 5286" no look-up gave
- [x] 8. Reports: Monday shows Saturday against the Saturday before; promises row
         hidden when no job had a ready time; open cash sheets only at trading
         branches; halted jobs say since when, and a cancelled job is no alert
- [x] 9. Area prices round to the nearest GHS 0.50, a piece at a time (quote_line)
- [x] 10. The price view takes decimal sizes (2.5 in)
- [x] 11. Tests

## Frontend (octos-web)
- [x] 12. NewJobModal: width and height take decimals, kept as typed

## Verify
- [x] 13. Full suite, build, a look at the size field

## Review (26 Nov 2026)
- be21g: 16 new tests (tests_owner_week_26nov); three older tests updated to
  the new rules (568.75 is now 569.00; Octos's price tools on the owner's
  line are named price_list and price, apart from the customer side's).
- Octos's tools on his line keep their own names: the same price list,
  reached through price_list and price.
- The halted alert now names the job and says since when, and the Eye shows
  the same words. A cancelled job drops out.
- Not done here: names on the staff screens (a mock first, as agreed).

# Customer chats of 25 and 26 Nov (26 Nov 2026)

Reviewed with Khofi. Grace's GHS 2 was an envelope added at the counter:
the quote was right. Shop status (lights out and the rest) is mocked
separately and waits for his look.

- [x] "Wooow thank you", "awesome thanks": goodbyes (GOODBYE_WORDS)
- [x] A file still arriving from WhatsApp: Octos waits for it (_still_reading),
      and the chat line says it's loading, never that it didn't come
- [x] Arriving mid-chat ("Im here" after sending a file): the welcome says the
      attendant has the file and the chat, instead of asking for files
- [x] A second job for an order already waiting at the counter: the job screen
      shows the code with "Use code" or "This new job replaces it" (cancelled
      once the new job saves). desk/waiting-for/, <id>/desk/replace/

## Review
- 7 new tests (tests_chat_review_26nov); full suite before delivery.
- A file is marked fetching when its download is queued (whatsapp_inbound._keep_media);
  Octos waits only on that mark. Waiting on any file without a copy held up 11
  older tests whose files never get one, and would hold a chat whose file record
  was made some other way.

# Shared links and a chat being read (27 Nov 2026)

Ekd sent two Adobe Acrobat links; Octos asked for the PDFs (the 24 Nov rule)
while Khofi was reading the chat, and Kingsford opened the links himself.
Khofi: Octos should open links and read them; a chat being read keeps Octos
quiet. The link "did nothing" when clicked: not reproduced (opens on phone
and computer in a portal-like page); asked which device and which link.

- [x] 1. services/shared_links.py: Google Drive and Docs, Dropbox, OneDrive,
         WeTransfer turned into a direct download; HTML back means private.
         Adobe Acrobat and Canva need a sign-in: left to the team.
- [x] 2. A link that can be opened becomes the customer's file in the chat
         (a document message, fetching until saved), measured like any file;
         Octos is woken for it once it's in (or failed)
- [x] 3. whatsapp_media.keep(): the save-and-measure half of fetch, shared
- [x] 4. Prompt: links we can open arrive as files; links we can't (Adobe,
         Canva, private): the team opens them, Octos asks only what's missing
         and promises no price
- [x] 5. A chat open in the inbox (shop hours): Octos waits up to 3 minutes for
         the person reading; nobody replies, it answers
- [x] 6. Tests

## Review (27 Nov 2026)
- 11 new tests (tests_links_and_reading); the 24 Nov shared-link test now
  checks the new rule.
- The link's file is a FROM_LINK message: read by Octos like any file, never
  the message answered (Message.NOT_TRIGGERS). The customer's message with
  the link is answered, after waiting for the file (fetching, 3 min at most).
- The reading wait covers messages with words only; greetings and files
  keep the counter's own rule (quiet at once, recorded).
- Live links can't be fetched from the sandbox: Google Drive, Dropbox,
  OneDrive and WeTransfer to be tried for real once deployed.

# Files at 62 and 124 seconds again (27 Nov 2026)
- [x] Today's files: 8 of 16 slow, all at ~60 or ~120 s, queue empty, worker idle
- [x] Cause: one 60 s timeout for connecting and reading the download; a dead address sat out the minute
- [x] Connecting gets 5 s, reading 30 s between pieces (whatsapp_media.WAIT_FOR_*), test in tests_files_fast
- [ ] After deploy: run the files-today check again; slow files should be gone or ~5-10 s

# An open chat holds Octos, it never silences it (27 Nov 2026)
Gifty (6 files), Moro ("Hi" + ticket), Joanbaby (photo): "a person has this chat
open", then nothing for 6-13 minutes. The counter rule stood down for good on a
greeting or a file; Khofi chose "wait, then answer".
- [x] counter.step: the open-chat skip removed
- [x] brain._being_read: greetings and files held too (3 min from the message, shop hours)
- [x] After the hold, the usual guards: a person who wrote, files already handled, a job made
- [x] Deleted at the customer's word: never-saved files marked too; fetch skips deleted files (Lorrey)
- [x] Tests: tests_open_chat_27nov (5), focus/octos_update/week_review moved to the new rule
- [ ] After deploy: a file sent to an open chat with nobody replying gets Octos's answer at ~3 min

# Chats 27-30 Nov 2026, read with Khofi
- [x] Biggest: no ready time once an order is passed to the team; a customer at a closed door is believed,
      and hand_to_person(urgent) tells the owner at once (owner_line.closed_door)
- [x] Christopher: the last of 5 rounds must answer (tool_choice none + LAST_ROUND_NOTE) and a person checks;
      failed runs keep their look-ups; a hand-over waits for a person whatever Octos said meanwhile
      (handover._waiting_on_handover), until a person replies or a job is made or linked
- [x] Reminders and take-backs only while the shop is open, the clock starting at opening (handover.shop_hours,
      shop_state.opened_today); a teammate's offer stands (prompt)
- [x] Kelvin, Lucid, Benedicat: never answer for the team or talk about what the system shows; no describing
      people in photos; anything before a person's hand-back is marked dealt with in Octos's history
- [x] Biggest's voice note then "Alright": not a goodbye while the note is unheard
- [x] Tests: tests_chat_review_30nov (14); reminder tests keep the shop open; full suite: only the 2 known finance failures
- [ ] After deploy: watch the next failed or handed-over chat for the reminder; owner gets 🚪 if a customer finds the door shut
- [ ] Later (Khofi to decide): Shop status notices (mock waiting); Octos turning typed text into a printable file

# A business on a person's number (30 Nov 2026, Dr. Dwumfour)
Mock: "Business on a person's number" (Design canvas). Khofi: Rep by default; on WhatsApp too.
- [x] CustomerProfile.phone optional (NULL, still unique); a person always keeps one (edit guard)
- [x] contact_person / contact_phone / on_borrowed_number: the rep's number when the business has none
- [x] customers/businesses.register_on_number; POST customers/<id>/business/; the only link can't be ended
- [x] Every send and print path uses contact_phone: receipts, job-to-chat link, lead, proforma, statement,
      labels, counter ready text, owner-line tools, serializers
- [x] Octos: set_up_business; send_proforma(for_business); unknown "company + contact" registers the person on
      the number and the business on theirs; the prompt names who they represent and when to ask
- [x] Quote panel: "A proforma in the name of" (GET <id>/quote/for/)
- [x] Counter: Register customer offers "with them as rep" when a business's number is a person's (checked in a browser)
- [x] Tests: apps.customers.tests_business_on_number (21); full suite: only the 2 known finance failures
- [ ] Not in this build: payment-link and pay-at-counter orders in a business's name (Octos sends a proforma instead);
      Octos asking "for you or the company?" with tap buttons (it asks in words)

# Chats of 1 Dec 2026, read with Khofi
- [x] Mr. Al-Hassan: "Hello there" on both receipts. names.WORD's class read "not ' or -", so hyphenated
      names were never names; now ' and - between letters are allowed, and Al-Hassan is capitalised per part
- [x] Celestine: files opened, a walk-in job made a minute later by the same person, still followed up at 11:00.
      settled.team_dealt_with counts a walk-in job by the opener within 15 minutes (not linked to her chat)
- [x] Mr. Abraham Darkwa: receipt "131026: Message undeliverable" and nothing else. A failed receipt now goes by
      SMS once (finance/services/receipt_sms, tasks.receipt_by_sms), with a note in the chat
- [x] Tests: tests_chat_review_1dec (10); full suite: only the 2 known finance failures

# Bill it: pay later (3 Dec 2026, Mr. Dwumfour and the busy company)
Mock: "Bill it, pay later" (Design canvas). Khofi: anyone can be billed; no credit account needs a reason;
due date is company policy, 7 days. "Make it exist first, then we tweak it."
- [x] finance/services/billing.py: preview, bill_later (done + handed over, out of the cashier queue, TAX invoice
      pay_later with due date), send_invoice (chat with PDF / approved invoice_due / SMS), owner told when no account
- [x] Credit account: must fit the limit, counting unpaid bills; suspended = no account
- [x] Part-payments: balance_service takes any amount up to what's owed on a billed job; settling marks the bill paid
- [x] remind_due (beat, hourly 7-17 at :05, shop open): one reminder on the due date, owner told "Due, not paid"
- [x] Proforma "Bill it" (bill_done): job + bill in one step, nothing half-done; "On credit" removed from Accept
- [x] API: jobs/<id>/bill/, proformas/<id>/bill/ (GET sheet, POST bill); balances rows and the job file carry `bill`
- [x] Invoice Send button really sends a bill (and says when nothing reached them)
- [x] Found on the way: InvoiceService imported the PDF builder from the wrong module (no PDF was ever made);
      the ?job= invoice filter (18 Nov) was lost in 1b2bf43, restored
- [x] Frontend: BillSheet (job page computer + phone, Proformas computer + phone); Balances "Billed · paying later",
      overdue first; PaymentModal "Paying now" with what's left. Checked in a browser end to end.
- [x] Tests: apps.finance.tests_billing (22); jobs/finance/communications: only the known sheet-PDF logo error (local media)
- [ ] After deploy: migrate finance; submit invoice_due + invoice_reminder templates; bill Mr. Dwumfour's job from its page
- [ ] Later: Monday report line for bills; blocking a price cut on a billed job on the server too (the screen hides it)

# Octos speaking after a person looked (4 Dec 2026, read with Khofi)
From the last 5 days' replies sent after a person opened a file or had the chat open:
- [x] Followed up after the file was opened (564, Celestine, Afia, 703, Fizzy: "You already printed it for me
      boss"): a file opened or a chat looked at is the team's; no follow-up to the customer. 30 minutes on with
      nothing done, the person who looked is nudged: "Needs you" naming them, plus their own notification
- [x] "What would you like done?" at exactly 2 minutes with the chat open (Johnson, Jap, kKD'26): focus faded when
      the inbox window was hidden. opened.seen_since: looked at since the message came counts for the 3-minute wait;
      a file alone a person looked at is theirs
- [x] Mr Adukor-Asola: after a person opened the visit's files, Octos answers questions only (Khofi's choice);
      instructions are the person's. Shop hours only
- [x] Tests: tests_seen_4dec (11); tests_open_chat_27nov updated to the new rule; full suite: only the local logo error
- [ ] After deploy: watch "Needs you" for the nudges, and that nobody waits past 30 minutes on a looked-at file

# Weekly filing stuck after filing (7 Dec 2026)
- [x] Week 30 Nov - 5 Dec crosses a month end: outstanding_week saw a half missing but always prepared from the
      Saturday, so it kept showing the filed December half and never the November one. Each half is now owed on
      its own (traded and unfiled), and the earliest is prepared from its own last day
- [x] Block names the part: "Monday, 30 November: the part of the week in November."
- [x] Tests: SplitWeekTests (3), failing before the fix

# Latency (7 Dec 2026): measure first, then the three sure fixes
Audit list given to Khofi (17 suspects, critical first). This delivery:
- [x] Step 0: core/timing.py times every /api/ request with its queries; slow ones (SLOW_REQUEST_MS, 1s) logged;
      totals per kind of request and live-update counts kept a day in Redis; `manage.py timings` also splits
      Octos's answers into planned pause / other waiting / work
- [x] Inbox list: each page's folder chips in 2 queries (was ~80 per load)
- [x] Open chat: messages and Octos runs asked of the database, senders joined (was the whole chat every 20s)
- [x] One announcement per chat per saved change; screens batch announcements for 600ms; chat events no longer
      fall through and reload the list twice
- [x] Tests: core.tests_timing (11); tests_live adjusted; full suite: only the local logo error
- [ ] After a day of numbers: decide on processes (Daphne x1), connection pool (psycopg 3), answers worker

# Security fixes (7 Dec 2026, from the review)
- [x] Real client address: DRF NUM_PROXIES (TRUSTED_PROXIES, 1) and core/client_ip.py for audit logs and the
      sandbox limit; GET /api/v1/core/my-address/ (owner) to check it
- [x] Seed scripts make a fresh password each run ('Farhat@2026' was live on finance@, belt@, regional@)
- [x] Django admin only at ADMIN_PATH (unset in production = off)
- [x] Paystack key has no default: unset refuses every webhook
- [x] core/guards.py: petty cash and floats and sheet notes = BM; a cashier counts only their own drawer, once;
      credit approval = belt manager; POS settle and transfer reconcile = finance/BM; invoices and receipts
      inside your branch (404 outside)
- [x] Hiring = HR roles; only the owner gives SUPER_ADMIN (onboarding could create any role)
- [x] Owner line: exact only for his own words (else a draft); after reading customer content, or when
      nobody asked, statements/receipts/approved messages/owed/stock wait for his Do it tap
- [x] Repo: pdf-check/ (real customer invoices), recon dumps, get_token.py removed; .dockerignore
- [x] Tests: core.tests_security_7dec (16); hr.tests stand-in user given the HR role; full suite: logo error only
- [ ] After deploy: check my-address shows his real IP; set ADMIN_PATH if he uses admin; hr@ role is HQ_HR_MANAGER
- [ ] Next: daily integrity report (be21u)

# The day's checks on the owner's line (7 Dec 2026)
- [x] finance/services/integrity.py: cancelled before payment (who took / who cancelled), files opened with nothing
      made (the 30-min nudges), drawers off, petty cash, wallet credit added/spent, price cuts, price-list changes,
      customers' numbers changed, files deleted, MoMo with no or a reused reference (90 days)
- [x] Sent Mon-Sat 20:50 (beat integrity-report), once a day; "Nothing stood out today" when quiet
- [x] Owner line tool day_checks (any date)
- [x] Price-list changes now recorded (spine price.changed) with who, was, now
- [x] Customer gets an SMS when change goes into their wallet
- [x] Tests: finance.tests_integrity (11); full suite: logo error only

# A walk-in's receipt on WhatsApp (8 Dec 2026)
- [x] The till's number box takes 024 412 3456, +233..., 233...; "Send on WhatsApp" turns on by itself when a
      number is typed for a walk-in; a wrong number shows in red; a known number shows their name
- [x] Receipt engine looks the number up: a known customer is named on the receipt and linked to the job;
      a new number goes as a walk-in (the old walk-in profile never saved: full_name has no setter)
- [x] Receipt screen: a number box when the receipt has none; send-whatsapp takes {phone}
- [x] The customers app's credit approval: belt manager or owner (missed on 7 Dec)
- [x] Tests: finance.tests_walkin_receipt (5); finance/jobs/customers/core: logo error only; checked in a browser

# A job or an invoice from a folder of files (10 Dec 2026, mock A + B's set-up column)
- [x] jobs/services/bulk_files.py: count each file (Word/PowerPoint through PDF, PDF, pictures; Excel asks),
      every page counted as it is (no blank skipping), colour pages found page by page (pypdfium2)
- [x] Each file held (StagedUpload, 6 h) behind a signed claim: pages and colour pages can't be typed over
- [x] POST jobs/files/count/ (one file) and jobs/files/quote/ (all rows, priced as job creation prices)
- [x] Job lines: a file's B&W and colour parts are two lines, pages from the claim; the file goes with the job once
- [x] Invoice (proforma): same lines; the files are held with it and go onto the job when it becomes one
- [x] New Job: "From files" tile, drop zone, for-all bar, rows with a set-up column (as found / all B&W / all colour,
      which services), copies, page strips; cart shows the files as one block
- [x] Dockerfile: Impress for PowerPoint; requirements: pypdfium2
- [x] Tests, build, browser check
- Review: every page counted (blank ones too, as decided); colour = a patch of real colour (photos, chart bars,
  boxes, a logo over ~1.5 cm); coloured text, blue links and Word's blue headings stay B&W; thin line charts read
  as B&W (the row can be set to All colour). Jobs: 17 new tests; full suite: logo error only; checked in a browser
  (desktop job + invoice, phone). A job's title now names each service once.
- Fix (10 Dec, evening): selecting many files at once failed. PDFium crashed the server when two files were read
  together (reproduced: "double free or corruption"); reads now take turns behind one lock. Test from 4 threads.
- Tweaks (10 Dec, evening): making the job moved each file by downloading and re-uploading it to R2 one by one;
  the job now takes the held file as it is (no copy). "For all files" changes every file as it is chosen (no
  Apply), and each row names the paper it prints on.

# The week's chats, read together (7-10 Dec 2026)
- [x] Beside a person: a plain question (hours, "is it ready?") nobody on the team answers in 3 minutes,
      Octos answers, only that; the chat stays theirs (GPS 41 min, Eunice never)
- [x] Shop closed and the person quiet for an hour: the chat comes back to Octos (Eunice 6:29am)
- [x] A business's automatic reply gets nothing (Naj Couture)
- [x] Never a name from something they send (Esther greeted "Nancy" from a CV)
- [x] Thank-yous: by 8:30pm for evening customers, none after 9pm (10:25pm, 10:30pm)
- Not Octos: Jasco and Medo scanned the counter QR, so the attendant had them (log: "signed qr"); no receipt
  either time. Esther's receipt said "Nancy": the record was named from her CV at the counter.
- Review: 13 new tests replay the chats; communications 815 OK; full suite: logo error only.

# Customers' files slow to arrive (11 Dec 2026)
- Data: 109 files this week: 70 ready in under 10s, 21 at ~62s, 18 at ~124s, none between; size no matter.
- Live timing: WhatsApp answers in 0.2-0.3s and the file downloads in 0.2-0.5s, so the minute is after.
- Cause: R2 client defaults (connect 60s, read 60s, then retry): one or two hung attempts per slow file.
- [x] R2 client: connect 5s, read 20s, keep-alive, standard retries (config/settings.py). Nothing else changes.
- [ ] After deploy: rerun the week's arrival script; expect no 62/124 cluster.

# Kevin's receipt "has no phone number" (11 Dec 2026)
- Cause: chat_customer made records from a chat's last 9 digits as Ghanaian (+1 651 767 2006 -> +233 517 672 006);
  the phone rule then rightly called it no number. Same code could also have matched a Ghanaian customer
  who shares the last 9 digits.
- [x] chat numbers read as international through apps.core.phones (bare WhatsApp digits get their +)
- [x] fix_chat_numbers: shows, then --apply puts the country back on records made from a foreign chat, and on
      their receipts; records older than the chat are listed for a person
- Found, not changed: regulars.instruction asks `customer_for_chat(...) is not None`, a tuple, so always True
  (Octos never asks a regular for details) and it makes a record for every chat it looks at. Ask Khofi.
- Review: communications/customers/finance/jobs 1548 tests, logo error only.

# Year-end card on WhatsApp (11 Dec 2026)
- Khofi: every registered customer, the card that fits each; WhatsApp only (SMS retired); no calendar emoji;
  the thank-you card mentions sending files on WhatsApp.
- [x] year_card_image.py: the card drawn as one picture in the page's design (Fraunces, DM Sans, Twemoji)
- [x] year_end_card template (marketing): the picture, "Hi {1}, thank you for being with Farhat Printing Press
      in {2}! ...", a View your card button to /y/<code>; whatsapp_templates --submit sends it with a sample
- [x] recipients: registered only (light chat-made records left out), foreign numbers included, opt-outs skipped
- [x] year_end_cards: dry run, --test (not marked sent), --send, --limit; stops on Meta's own limits; reruns skip sent
- [x] print-octos card page: 🌱 and 🎉 for 📅, WhatsApp line
- Review: storefront/communications/finance 1294 tests (logo error only); pictures checked by eye.

## 14 Dec 2026 — be22f / ow21t: the statement where Khofi works, and the cards on their own
- [x] can_make_statement on an account: the investor statement for its own branch, nothing else of the owner's.
      Khofi's Branch Manager account in the desktop app gets the Reports & Filing tab. Turned on by hand on Railway.
- [x] /me sends can_make_statement; can_generate_branch_statement stays the owner's mark (login sends it to the Eye).
- [x] branch-statement: the owner may add &branch=<id>; anyone else gets their own branch.
- [x] The Eye's Money lens: an Investor Statement pane for the branch in view, or the owner's own branch.
- [x] Year-end cards on their own: 10:00 each morning, 18-31 December, YEAR_CARD_DAILY (250) a day,
      cards sent by hand that day counted; opted-out and no-WhatsApp don't use a place; Meta's stops end the
      morning; the owner hears how each morning went. send_batch shared by the command and the task.
- [x] Tests: tests_statement_access (4), DailyBatchTests (6). Browser: BM tab download, Eye desktop and phone.

## 15 Dec 2026 — be22g / ow21u: the attendant's Today, in the newer design
- [x] Today rebuilt from Khofi's design: greeting (streak), four tiles (jobs today against her usual,
      waiting to pay, in progress, ready or done), scan-ins, Incoming (front-desk orders nobody has taken,
      Take it → Work), My jobs today with stage filters and search, New job (locks at recording close),
      My shift (opened / new jobs until / sign off by, countdown), Needs you, quick actions
      (Register customer, Hand over a job, Check a price in a window, Price list). Confetti kept.
- [x] Sign-off left where it was: the banner above every page and the rail under the top bar.
- [x] Menu: bigger rows, a soft red tile for the open page, no section headings; Pickup is Handover.
- [x] Attendant portal 90rem wide (top bar, info strip, body); the desktop app's logo lines up with it.
- [x] Top bar pill: "Sign off by" once the shift has ended; rail track grey on the white bar.
- [x] attendant/today: every job today (up to 80) with stage, title, service, quantity, source; me.stages.
- [x] Tests: StageTests (2); apps.jobs 542 OK. Browser: day, evening (clock at 19:52), phone, dark, Take it.
- Dropped from Today (still in the portal): the target ring (now inside Jobs today), Team today,
  the price-check card (now a quick action). Scan / Passport photo quick actions need New job to
  open with a service chosen: not built.

## 17 Dec 2026 — be22h: the year-end card as their own video
- [x] year_card_video.render(card): the card told as a ~10s story (red opening with their name, the curtain
      lifts, the medal drops, tiles pop and count, biggest month, Afehyia pa! with confetti, the finished card).
      Pillow frames with the card picture's own pieces, ffmpeg (already in the Dockerfile) → 720x1280 H.264, ~0.6 MB.
- [x] year_end_card_video: MARKETING, VIDEO header, "…We made you a little thank-you video. Press play ▶️
      Afehyia pa! ✨", the same View your card button. whatsapp_templates --submit uploads a sample video.
- [x] send_template_to(video=…); send_whatsapp makes the video just before it goes; if it can't, the picture
      message goes instead. YEAR_CARD_FORMAT=picture switches back to the picture for everyone.
- [x] The morning in chunks of 25 (each video takes seconds): the task runs again for the next chunk, never two
      at once (cache lock); the owner hears once, at the end, with the whole morning's numbers.
- [x] Tests: VideoCardTests (4), ChunkedMorningTests (2), the video submission; storefront + communications 1159 OK.
- [ ] Khofi: YEAR_CARD_DAILY=0 until Meta approves year_end_card_video; then --test to his phone; then back to 250.
