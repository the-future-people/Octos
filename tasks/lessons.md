# Lessons

Rules that stop a repeat. Short and imperative. Append only; nothing here
gets deleted because a rule stopped being fresh.

---

## Before debugging an import error, grep for stray imports

An editor's auto-import put `from pdb import pm` at line 1 of three
separate files. In two it shadowed a real import and broke it; in the
third it sat above a working import of the same name, so the tests
passed for the wrong reason.

```
Get-ChildItem apps -Recurse -Filter *.py | Select-String -Pattern "from pdb import|import pdb|breakpoint\(\)" -Encoding UTF8
```

A sweep that returns nothing is not proof — run it again after the edit
that triggered the auto-import.

---

## A file that looks unsaved may have saved somewhere else

A test class pasted "into tests.py" landed in `apps/jobs/tests.py`
instead of `apps/finance/tests.py`. Searching the intended file found
nothing, which read as a failed save. It only surfaced when a broader
suite ran and the duplicate failed.

Searching the file you expect proves absence there, not everywhere.
Search both candidates.

---

## Compare hashes before refactoring a file that looks familiar

`apps/finance/services/close_service.py` was byte-for-byte identical to
`apps/finance/monthly_close_engine.py` — 1,071 lines, imported by
nothing, sitting among real services. Editing the wrong one would have
passed every test and changed nothing in production.

```
docker-compose exec web python -c "import hashlib; print(hashlib.md5(open('<path>','rb').read()).hexdigest())"
```

---

## `manage.py check` proves nothing about a code path

Faults that passed `check` and only failed when the path ran:

- `quote.line_items` where the parameter was `proforma` — proforma
  conversion had never run once
- `self.canvas` against ReportLab's `self.canv` — the weekly PDF never
  rendered, and a broad `except` swallowed it every week
- `signed['variance']` referenced where `signed` was never assigned
- `outstanding_week` missing its last two lines
- a moved function's call site left with no import

Run the path. If it can't be run, write a test that runs it.

---

## After moving a function, check every call site for its import

Moving `_generate_weekly_pdf` out of `views.py` left the call behind
with no import. `check` passed. It would have raised `NameError` on the
first download, and the surrounding `except Exception` would have
reported "PDF generation failed" with no cause.

```
Select-String -Path <file> -Pattern "<function_name>" -Encoding UTF8
```

Two lines expected: the import and the call.

---

## A broad `except` around generation hides the bug for months

The weekly PDF raised on every render and nobody knew, because the
caller caught everything. Where a broad `except` is unavoidable, log the
exception with `exc_info=True` — and write a test that asserts real
bytes come out.

---

## Test fixtures that compute dates can collide on one weekday only

`make_sheet(days_ago)` counted calendar days then stepped back off
Sunday. On a Monday, `days_ago=2` and `days_ago=3` both landed on the
same Saturday: same branch, same date, unique constraint. It failed one
day in seven, which is worse than failing always — the first instinct on
a Monday is that you broke it.

Count trading days, not calendar days, when the fixture means trading
days.

---

## Knowledge written out by hand in many places will drift

Payment methods were declared in about twenty files. The greys in five
PDF builders all disagreed. Both were fixed by one source of truth:
`apps/finance/payment_methods.py` and `apps/core/pdf/base.py`.

When the same fact appears in a third file, stop and make a registry.

---

## An `if/elif` chain over data values drops what it does not recognise

`_snapshot_totals` sorted receipts by method with `if/elif` and no
`else`. An unrecognised method landed in no total at all — money gone
from the books with no error raised.

Every such chain needs an `else` that logs what it could not place.

---

## Naming fields by hand in `update_fields` defeats a registry

The totals were computed from the registry and then saved with a
hardcoded `update_fields` list, so `total_online` was calculated
correctly and discarded. Build the list from the same source as the
values.

---

## Pin behaviour with tests before a refactor, not after

Every migration onto the payment registry followed the same order: write
tests asserting what the code produces today, watch them pass, swap the
internals, watch the same tests still pass. The numbers never moved, and
we knew it rather than hoped it.

---

## A guard written for one case will refuse its opposite

- Recovery assumed a stranded sheet meant the cashier never signed. Both
  real cases were the reverse.
- Submission assumed a week is filed on its Saturday. A week that missed
  its Saturday could never be filed at all.

Write the rule for the case you have not thought of yet, or make it
flag rather than block.

---

## A warning that fires every time stops being read

The sign-off wizard warned about pending jobs every single evening, so
the warning was ticked rather than read, and a mis-click closed a day
with twelve jobs outstanding. The weekly filing's low-stock alert lists
seven machines every week for the same reason.

If a flag fires on a normal day, it is not a flag.

---

## PowerShell output is not the file

`Select-Object` strips blank lines and the console mangles box-drawing
characters, so find-blocks reconstructed from console output do not
match. Use `Select-String -Context` to read raw text, and never copy a
Find block out of a terminal.

---

## Prefer a new file over a third paste into a long one

A mid-file paste destroyed `MonthlyTab` entirely once. For large moves,
extract by line range in PowerShell rather than retyping:

```
$lines = Get-Content -Encoding UTF8 <file>
$body  = $lines[<start>..<end>]
```

Nothing retyped, nothing mistranscribed.

---

## Check where the data lives before debugging the code

`PredictionService` logged "gave up walking the calendar" locally and
worked correctly on Railway. The home database has no branch and no
users, so anything needing real data cannot be reproduced there.

---

## Measure before building

Three of the v3 prediction proposal's investigations were measured in an
afternoon; two came back negative. Ask "if this signal worked perfectly,
how much would it improve?" before building it.

---

## Two unpushed commits look exactly like a broken feature

Twice a "missing feature" was working code that had never been deployed.
`git status` on both repos before concluding anything is broken.

# Lessons — additions, 29 September 2026

Append these to `tasks/lessons.md`. Existing entries stay as they are.

---

## A test that depends on when it runs will fail when you are not looking

Two in one day:

- `make_sheet` counted calendar days then stepped back off Sunday, so on
  a Monday `days_ago=2` and `days_ago=3` landed on the same Saturday and
  collided on a unique constraint. One day in seven.
- `DeriveJobTypeTests` called `save_draft`, which refuses after the shift
  ends. Green all afternoon, red at 19:30.

Freeze the clock or patch the gate. A suite that fails at certain hours
teaches you to distrust it, and the first instinct on a Monday morning is
that you broke something.

```python
@patch('apps.finance.sheet_engine.SheetEngine.get_branch_lock_status',
       return_value={'can_create_jobs': True, 'lock_reason': ''})
```

A class-level patch passes the mock to every test method, so each one
needs an extra parameter. Miss one and it errors with "takes 1 positional
argument but 2 were given".

---

## A paste can delete the function above it

`square_feet` vanished when the block meant to sit above it replaced it
instead. The tests then failed on an import error that looked like the
new code was wrong.

After any large paste, list what is actually in the file before
debugging what it does:

```
Select-String -Path <file> -Pattern "^def |^class " -Encoding UTF8
```

---

## The same calculation in two languages will drift

`NewJobModal.jsx` reimplemented the pricing engine in JavaScript for
speed. By the time anyone looked, it was missing the piece count on area
services and knew nothing about the minimum price, so a small banner
quoted at 3.25 on screen and cost 10.00 on the server.

Every price now comes from the server. The 400ms debounce means one call
per pause, not per keystroke.

---

## Hardcoding a service's fields invites the next one

Binding's ring size and passport's output mode were each written by hand
into the modal's state, the modal's render, the price endpoint and the
payload. Four places, twice over. A third service would have been twelve.

`spec_template` existed the whole time and nothing rendered it.

---

## A field nobody renders is not a working feature

`spec_template` was written by two seed commands, exposed in a
serializer, and read by no UI at all. The Production tab showed services
with no way to enter their specifications.

Before building on a field, grep for something that reads it.

---

## Clamp input on blur, not on every keystroke

`Math.max(min, parseInt(value))` in an `onChange` turned the first digit
of 168 into a 6, so no three-digit number could be typed at all. Keep the
raw value while typing; correct it when the field loses focus.

---

## An if/elif over units will silently drop one of them

`calculate` multiplied area services by the area and ignored `pages`
entirely, so four banners priced as one. The branch looked complete and
had been there since the engine was written.

Any branch that handles some inputs differently needs a test per branch,
not per function.

# Lessons — additions, 1 October 2026

Append to `tasks/lessons.md`.

---

## A value that lives in two places will be read from the wrong one

`pages` existed as a column on the line item and, once the spec form
arrived, inside `specifications`. The form sent it to the spec; pricing
read the column, which stayed at 1. Ten copies of a two-page document
were billed as ten single sheets.

Three jobs went out undercharged in a single morning, and it was only
caught because the cashier's figure was lower than the one recorded.

Reconciled in the model's `save`, not in the four places a line item is
created, because the fifth would have been missed too.

**When a form starts collecting something the model already had a column
for, one of them has to win, explicitly.**

---

## A fallback nothing has ever used is not working code

`PricingRule` has always fallen back to a company-wide rule when no
branch rule exists. The storefront was the first caller to ask for a
price with no branch, and it crashed three times in a row on three
different lines — the cache key, the result dict, the error message —
each assuming a branch was there.

The path existed in the data model, in the query, and in nobody's
execution.

---

## Seeded data that looks real will be trusted

127 branch pricing rules were seeded at some point for six branches,
five of which do not trade. 91 were identical copies of the company
rule. One was not: A3 Binding at Westland had no ring-size tiers, so
every binding charged 20 regardless of spine thickness, where the
company rule would have charged 25 and 35 for the larger sizes.

Nobody wrote that rule deliberately. It was a seed command being
helpful.

**Before building on reference data, check how much of it was typed by a
person.**

---

## Tests that share a unique value interfere with each other

Three tests in one class used the same default phone number against a
model with `unique=True` on it. Each passed alone and two failed in the
class, depending on what ran first.

**A fixture default on a unique field is a collision waiting for a
second test.**

---

## Throttle counters live in the cache and do not roll back

The storefront is the first unauthenticated surface in Octos, so it was
the first thing to meet the global 20-per-minute anonymous limit. Fifteen
tests in a row tripped it, and every test afterwards failed with errors
that looked nothing like rate limiting.

`cache.clear()` in `setUp` for any class that calls a throttled endpoint.

And the discovery mattered more than the fix: 20 a minute would have
locked a real customer out halfway through specifying a banner, since
every change of width, height or quantity is a request.

---

## `from X import X` is not `import X`

The editor auto-imported `from random import random`, so `random.choice`
did not exist. Same family as the `from pdb import pm` entries above —
an auto-import that is plausible, wrong, and only fails when the line
runs.

---

## PowerShell eats nested quotes

`c.execute(\"SELECT …\")` inside a double-quoted `-c` argument is a
parser error. Use single quotes inside, or pass the value as a
parameter:

```
c.execute('SELECT to_regclass(%s)', ['sequence_name'])
```

---

## `manage.py shell` cannot exercise views

`APIClient` sends the host `testserver`, which real settings reject with
`DisallowedHost`. Django adds it automatically inside the test runner and
nowhere else.

**A view check belongs in a test, not in a shell session.**

---

## Reading the maximum and adding one is a race

`ProformaInvoice.generate_proforma_number` and
`Receipt.generate_receipt_number` both read the highest number so far and
add one. The docstring says to call it in a transaction, which makes the
second caller fail cleanly rather than corrupt — it does not make it
succeed.

Safe when one member of staff creates one document at a time. Not safe
on a public website, where two strangers can click in the same
millisecond. The storefront uses a Postgres sequence instead.

Receipts become a real risk the day two cashiers work one branch.

# Lessons — 8 and 9 October 2026

Append to `tasks/lessons.md`.

---

## Search for the thing by what it does, not by what you would call it

A ready-time engine was written from scratch while `PredictionService`
already existed, was already wired to the coordinator board, and was better
than the replacement.

Searching for "estimate" found nothing. Searching for "ready", "predict" or
"when will it be done" would have found it in seconds.

Before building anything that sounds like it might already exist, search for
the **behaviour** across several words, and check whether anything calls it.
This is the second time — `close_service.py` was the first.

---

## A dependency used only inside a mocked function is untested

`requests` was never in `requirements.txt`. Every payment test mocked
`paystack.initialise`, so the module's import line never ran, and the first
real payment in production would have failed.

Any module that reaches the outside world needs one test that simply
imports it and checks its functions exist.

---

## A test can pass on two zeros

`assertAlmostEqual(together, alone / 2)` holds when both are zero. Asserting
that the thing being measured is non-zero first is what makes the comparison
mean anything.

Same shape as the "unknown payment method" test that stopped meaning
anything once `ONLINE` existed.

---

## A test appended to a long file joins whichever class is last

Three times now, a test meant for one class landed in another, where its
helpers do not exist. Pasting into open space at the end of a file is the
cause.

Attach new tests by editing a method that is already in the right class —
find its last test, and add after it in the same change.

---

## Django in Docker does not always reload `urls.py`

An HTML 404 rather than DRF's JSON means the view was never reached. A
registered route that still 404s is a container serving stale code:
`docker-compose restart web`.

---

## A shared API client's content type breaks file uploads

The storefront client sets `Content-Type: application/json` globally.
A `FormData` body sent through it arrives with no fields at all — no token,
so the order is not found, and the error is a 404 that looks like a missing
route.

Uploads bypass the shared client entirely.

---

## A file input does not fire when the same file is chosen twice

`onChange` fires on change, and picking the same file is not one. Clearing
`e.target.value` immediately after reading the file makes every pick count —
without it, a customer who re-exports their artwork under the same name taps
and nothing happens.

---

## A fixture with two helpers needs both fixing

Adding a rule that payment requires a branch broke six tests. Fixing
`_order_for` left `_order` untouched, and three stayed broken through
another round.

When a new requirement breaks tests, fix every helper that builds the
object, not the first one found.

---

## Reading the catalogue is reading the business

The machine catalogue gave real figures — 39 m²/h at 4 pass, not the 62.9
headline, and a vinyl cutter that stops at 680mm so banners are hand-cut.
Guessing those numbers would have produced plausible estimates that were
wrong in a way nobody would have caught until customers complained.

When a figure can be looked up, look it up.

# Lessons

Rules that stop a repeat. Short and imperative. Append only; nothing here
gets deleted because a rule stopped being fresh.

---

## Before debugging an import error, grep for stray imports

An editor's auto-import put `from pdb import pm` at line 1 of three
separate files. In two it shadowed a real import and broke it; in the
third it sat above a working import of the same name, so the tests
passed for the wrong reason.

```
Get-ChildItem apps -Recurse -Filter *.py | Select-String -Pattern "from pdb import|import pdb|breakpoint\(\)" -Encoding UTF8
```

A sweep that returns nothing is not proof — run it again after the edit
that triggered the auto-import.

---

## A file that looks unsaved may have saved somewhere else

A test class pasted "into tests.py" landed in `apps/jobs/tests.py`
instead of `apps/finance/tests.py`. Searching the intended file found
nothing, which read as a failed save. It only surfaced when a broader
suite ran and the duplicate failed.

Searching the file you expect proves absence there, not everywhere.
Search both candidates.

---

## Compare hashes before refactoring a file that looks familiar

`apps/finance/services/close_service.py` was byte-for-byte identical to
`apps/finance/monthly_close_engine.py` — 1,071 lines, imported by
nothing, sitting among real services. Editing the wrong one would have
passed every test and changed nothing in production.

```
docker-compose exec web python -c "import hashlib; print(hashlib.md5(open('<path>','rb').read()).hexdigest())"
```

---

## `manage.py check` proves nothing about a code path

Faults that passed `check` and only failed when the path ran:

- `quote.line_items` where the parameter was `proforma` — proforma
  conversion had never run once
- `self.canvas` against ReportLab's `self.canv` — the weekly PDF never
  rendered, and a broad `except` swallowed it every week
- `signed['variance']` referenced where `signed` was never assigned
- `outstanding_week` missing its last two lines
- a moved function's call site left with no import

Run the path. If it can't be run, write a test that runs it.

---

## After moving a function, check every call site for its import

Moving `_generate_weekly_pdf` out of `views.py` left the call behind
with no import. `check` passed. It would have raised `NameError` on the
first download, and the surrounding `except Exception` would have
reported "PDF generation failed" with no cause.

```
Select-String -Path <file> -Pattern "<function_name>" -Encoding UTF8
```

Two lines expected: the import and the call.

---

## A broad `except` around generation hides the bug for months

The weekly PDF raised on every render and nobody knew, because the
caller caught everything. Where a broad `except` is unavoidable, log the
exception with `exc_info=True` — and write a test that asserts real
bytes come out.

---

## Test fixtures that compute dates can collide on one weekday only

`make_sheet(days_ago)` counted calendar days then stepped back off
Sunday. On a Monday, `days_ago=2` and `days_ago=3` both landed on the
same Saturday: same branch, same date, unique constraint. It failed one
day in seven, which is worse than failing always — the first instinct on
a Monday is that you broke it.

Count trading days, not calendar days, when the fixture means trading
days.

---

## Knowledge written out by hand in many places will drift

Payment methods were declared in about twenty files. The greys in five
PDF builders all disagreed. Both were fixed by one source of truth:
`apps/finance/payment_methods.py` and `apps/core/pdf/base.py`.

When the same fact appears in a third file, stop and make a registry.

---

## An `if/elif` chain over data values drops what it does not recognise

`_snapshot_totals` sorted receipts by method with `if/elif` and no
`else`. An unrecognised method landed in no total at all — money gone
from the books with no error raised.

Every such chain needs an `else` that logs what it could not place.

---

## Naming fields by hand in `update_fields` defeats a registry

The totals were computed from the registry and then saved with a
hardcoded `update_fields` list, so `total_online` was calculated
correctly and discarded. Build the list from the same source as the
values.

---

## Pin behaviour with tests before a refactor, not after

Every migration onto the payment registry followed the same order: write
tests asserting what the code produces today, watch them pass, swap the
internals, watch the same tests still pass. The numbers never moved, and
we knew it rather than hoped it.

---

## A guard written for one case will refuse its opposite

- Recovery assumed a stranded sheet meant the cashier never signed. Both
  real cases were the reverse.
- Submission assumed a week is filed on its Saturday. A week that missed
  its Saturday could never be filed at all.

Write the rule for the case you have not thought of yet, or make it
flag rather than block.

---

## A warning that fires every time stops being read

The sign-off wizard warned about pending jobs every single evening, so
the warning was ticked rather than read, and a mis-click closed a day
with twelve jobs outstanding. The weekly filing's low-stock alert lists
seven machines every week for the same reason.

If a flag fires on a normal day, it is not a flag.

---

## PowerShell output is not the file

`Select-Object` strips blank lines and the console mangles box-drawing
characters, so find-blocks reconstructed from console output do not
match. Use `Select-String -Context` to read raw text, and never copy a
Find block out of a terminal.

---

## Prefer a new file over a third paste into a long one

A mid-file paste destroyed `MonthlyTab` entirely once. For large moves,
extract by line range in PowerShell rather than retyping:

```
$lines = Get-Content -Encoding UTF8 <file>
$body  = $lines[<start>..<end>]
```

Nothing retyped, nothing mistranscribed.

---

## Check where the data lives before debugging the code

`PredictionService` logged "gave up walking the calendar" locally and
worked correctly on Railway. The home database has no branch and no
users, so anything needing real data cannot be reproduced there.

---

## Measure before building

Three of the v3 prediction proposal's investigations were measured in an
afternoon; two came back negative. Ask "if this signal worked perfectly,
how much would it improve?" before building it.

---

## Two unpushed commits look exactly like a broken feature

Twice a "missing feature" was working code that had never been deployed.
`git status` on both repos before concluding anything is broken.

---

## A command in the Railway shell uses Railway's copy of the file

Writing a management command locally and running it remotely does
nothing until the push has deployed. This cost four separate rounds in
one evening before anyone said it out loud.

The same applies to a seed: `seed_floor` run on Railway seeds from
Railway's `seed_floor.py`, not the one just edited on the laptop.

---

## Migrations run in the Dockerfile, so a bad one takes production down

The container's CMD is `migrate --noinput && daphne ...`. A migration
that exits non-zero means daphne never starts, the healthcheck fails,
`railway.toml` restarts three times, and there is no shell to get into
because no container is running.

The deploy logs of that specific deployment are the only way in. The
service-wide log stream shows the *old* container being stopped, which
looks like something else entirely.

---

## A unique column cannot be added to a populated table with a blank default

Every existing row shares the empty value and Postgres refuses to build
the index. Three steps:

1. `AddField` without the constraint — and without `db_index`
2. `RunPython` filling every row
3. `AlterField` adding `unique=True`

`db_index=True` on step 1 makes Postgres create the same index twice and
refuse the duplicate — which reads as a leftover index and sends you
dropping things that were never the problem.

It passes locally on a near-empty table and fails on production. Test
schema changes against data.

---

## Railway scopes environment variables per service

A key set on the web service is invisible to the Celery worker. Payment
texts logged "SMS not sent (no API key)" while manual sends from the web
shell worked perfectly — same code, same key name, different container.

Use shared project-level variables.

---

## A setting read with `getattr(settings, 'X', '')` never fails loudly

`MNOTIFY_API_KEY` was absent from `settings.py` entirely. Every SMS was
logged instead of sent, for weeks, and nothing anywhere said so.

A default that means "do nothing" is worse than a crash.

---

## Celery's explicit `autodiscover_tasks` list silently drops what is missing

`apps.storefront` was absent, so the webhook queued `convert_order`, the
worker found nothing registered, and the message was discarded with a
FAILURE carrying no traceback.

The comment above that list predicted this exact failure and it happened
anyway. A bare `autodiscover_tasks()` scanning `INSTALLED_APPS` cannot
forget an app.

---

## A masked field copies its mask

Paystack's secret key shows as bullets until revealed. Copying it gave
48 bullet characters, which failed as a latin-1 encoding error on an
HTTP header — an error naming nothing about the real cause.

Reveal, then copy.

---

## A test helper that discards the status code hides every failure

`return response.data` on a 404 gives `None`, and the error surfaces
later as "NoneType is not subscriptable" with no hint of what went
wrong. Assert 200 inside the helper.

---

## Swallowing a database error inside `transaction.atomic()` rescues nothing

Postgres refuses every subsequent query in that transaction, so the
failure resurfaces somewhere more confusing. Either let it raise, or do
the fallible work outside the block.

Django's `TestCase` wraps each test in its own transaction, so "outside
the atomic block" in application code is still inside the test's one.

---

## A model built around one channel encodes that channel in its required fields

`Job.intake_by`, `Receipt.cashier`, `Receipt.daily_sheet` and
`JobFile.uploaded_by` all assumed a person at a counter. An online order
has none of them, and each surfaced one at a time as an IntegrityError
over an hour.

When adding a second channel, read the first channel's required fields
before writing anything.

---

## Railway volumes attach to one service

The web container's uploads are invisible to the worker, so conversion
copied artwork that was not there. Media moved to Cloudflare R2.

---

## Run `npm run build` before pushing the frontend

A route referencing a component with no import blanked the entire
storefront in production. The build catches it in under a second.

Three separate crashes came from a new import sitting beside the old one
rather than replacing it: `Identifier 'X' has already been declared`.

---

## A paste that stops partway leaves a function with no return

`_lines_with_artwork` ended at `lines = []` and returned `None`, which
surfaced as a 200 response with a null body. The symptom was nowhere
near the cause, and four rounds went into database archaeology first.

When a function returns `None` unexpectedly, read the function before
theorising.

---

## Don't move people automatically

An auto-redirect on the payment confirmation page went wrong three
different ways: stranded on reload, hung waiting for cleared storage,
and gone before anyone could copy the link.

The page is the destination.

---

## Don't put anything load-bearing in browser storage

A cleared cart, a second device, or a reload an hour later all have to
work. Ask the server, with something from the URL.

---

## Never tell someone a payment failed when it might not have

They will pay again. Say it is being confirmed, and let the text catch
up.

---

## A refusal should name what the person can do about it

Six lines of "Madina Branch has no large format printer" tells a
customer nothing. "SAV Sticker isn't something we can make right now —
remove it, or call us" does.

Internal detail belongs in the log, not on the screen.

## 13 October 2026

- Assert against model constants (`Job.Payment.SETTLED`), never string literals. A literal test pins whatever the code wrote.
- `choices` are not enforced on `create()` or `.update()`. Check any new writer to a state field against the enum.
- Correct data by what it is linked to (`OnlineOrder`), not by a label that may itself be wrong (`intake_channel`).
- After a push, confirm the worker's active deploy, not just the web service's. Conversion and the ready text run in the worker.
- Check `git log origin/main` before testing a deploy. A pasted commit block can silently not run, and a push can fail on the network.
- Load test objects the way the views load them. Views prefetch; a fresh object hides stale-cache bugs.
- See a regression test fail without the fix before trusting it.
- Rebuild `$labels` before every full test run; a stale list silently skips new test files.

## 14 to 17 October 2026

### Files and editing

- **After a commit, read `git status` before moving on.** The `JobStep`
  model and its migration were left out of the commit that depended on
  them; a push would have broken the deploy. An untracked file the
  commit needed is a broken commit.
- **Confirm a pasted file landed in the right file.** The floor views
  were pasted into `steps.py`, and the API file into `MachineLanes.jsx`.
  A `Select-String` count of the class or function in each file catches
  it before anything runs.
- **Give whole files when an edit touches several places.** Several
  Find/Change blocks in one file is where pastes go wrong.
- **Two different files never share a name in one delivery.** The model
  and the service were both `final_check.py`; the model went in both
  places. Name them so they cannot be confused.
- **File names must match their imports exactly, capitals included.**
  `Finalcheckmodal.jsx` worked on Windows, which ignores case, and would
  have failed on Vercel's Linux build. Renaming only the capitals takes
  two steps on Windows.
- **Watch for editor auto-imports.** VS Code added
  `from django.template.backends import django` to a migration, and
  `django.db...` then failed. Prefer `models.SET_NULL` over the long path.
- **PowerShell's `-Path apps\**\*.py` does not recurse.** Use
  `Get-ChildItem -Recurse`, or name the file.
- **Line numbers move; search by name.** Reading "lines 1278–1385" after
  a day of edits caught the wrong code. Find the `class` or `def` first.

### Django and the database

- **`select_for_update()` cannot lock the nullable side of a join.**
  With `select_related` over a nullable foreign key, PostgreSQL refuses.
  Use `select_for_update(of=('self',))`.
- **Help text is part of a migration.** Rewording a field's help text
  made Django want a new migration. After a hand-written migration, run
  `makemigrations --check --dry-run`; it must say "No changes detected".
- **A test's rollback restores the database, not the cache.** Prices
  cached in one test leaked into the next. Tests that price anything
  clear the cache in `setUp`.
- **A cache needs invalidating where the data changes.** The pricing
  rule cache held a changed price for five minutes; a signal on save and
  delete clears it. Queryset `.update()` skips signals, so prices are
  changed by saving.
- **A new boolean with `default=False` empties whatever filters on it**
  until data sets it. `Service.online` emptied the storefront catalogue
  between the deploy and the seed. Plan the seed straight after.
- **Run a data change only once the code that reads it is deployed.**
  A GHS 30 minimum meant "per line" only under the new engine; under the
  old one it would have been GHS 30 a piece.
- **A test run that finds the test database "in use"** has a stuck
  connection from an earlier run. Restart the web container.

### Pricing

- **Read how the engine uses a value before passing it.** Tier flat
  prices are multiplied by `pages`, so passing a page count to an
  envelope multiplied its price. Pass only what selects a tier.
- **Look at the live rules before designing around them.** Binding was
  priced by ring size, not sheet count; the tiers in production said so.

### The frontend

- **A fresh `[]` fallback in a hook's dependencies re-runs it forever.**
  `service?.addons || []` made a new list each render and would have
  re-asked for the price in a loop. Hold it with `useMemo`.
- **A browser will not frame another site's page** that sets
  `X-Frame-Options`. Fetch the file and frame a local copy.
- **When the frontend and backend must change together,** push the
  backend, wait for the deploy, push the frontend straight after, and
  expect the old page to meet the new rules for a minute.
- **Vercel deploys the frontend, Railway the backend.** "Is it deployed"
  is two questions, asked in two places.

### Reading the floor

- **A rule written from one example breaks on the next.** "A station
  with no machine types is a bench" held for hand finishing and broke on
  cutting, which has machines for other work. Decide from the specific
  route step, not the general station.

  ## 18–20 October 2026

### Testing
- **Name test files, never folders.** `apps` is a namespace package, so `manage.py test apps.jobs` fails with "expected str … not NoneType". Build the labels from the files (the `$labels` loop) and pass those.
- **A test that counts queued on-commit callbacks breaks when a new callback joins.** When adding one (the silent nudge), make the test check each callback by name rather than raising the number.
- **Pasted test methods need their 4-space indent.** An unindented `def` leaves the class and gives "unindent does not match any outer indentation level". Show lines with `[ ]` brackets and `→` for tabs to see it.

### Windows, OneDrive, PowerShell
- **OneDrive placeholders hide folders from recursive searches** (mode `l`, e.g. `dar--l`). Go into the folder directly rather than searching from above.
- **The Desktop lives in OneDrive** (`OneDrive\Desktop`); `$HOME\Desktop` does not exist. Save scratch files in the project and delete them before committing.
- **`mkdir` with braces is literal in PowerShell**: `{api,components}` makes a folder with that name. Remove with `Remove-Item -LiteralPath … -Recurse`.
- **`git add` with one missing path adds nothing at all**, so the commit and push that follow are empty. Check `git status` after adding.

### Where a change shows
- **The preview shows this machine; the website shows GitHub; the phone shows the last APK.** A change reaches the website when pushed, and the phone when the APK is rebuilt and reinstalled.
- **The app preview needs `?app`**, remembered in localStorage until `?web`. `npx vite --mode app` talks to Railway; plain `npx vite` to local Docker.

### Server
- **A cached list must be cleared whenever its source changes**, not only on create. The services list was cached 30 minutes and only creating a service cleared it, so photos and descriptions seemed to "need time to sync". A post_save/post_delete signal on Service now clears it.
- **Paged responses must be followed to the end.** The BM catalogue read only page one of prices (20), so every later service looked unpriced. Lists a screen needs whole: `pagination_class = None`, and the front end follows `next` anyway.
- **Company-wide prices are read with `?company=1`.** Reading by branch found nothing once branch prices were removed, and setting a branch price silently overrode the company one.
- **A service function that raises ValueError needs its view to catch it**, or a duplicate name is a 500 and the form says only "Failed".
- **R2 API keys are scoped per bucket.** A new bucket needs adding to the token, or every request is a 403 (HeadObject: Forbidden).
- **Catalogue photos are public; customer files are private.** Never serve a catalogue photo through MEDIA_URL (it checks who is asking); never put customer artwork in the public bucket.
- **Photos straight from a generator or phone are 2–6 MB.** Convert to ~1200×800 JPG (about 150 KB) before they go anywhere near the app or a bucket.

### App behaviour
- **Watch by moment, not by stage.** A ready order is the one being collected right now, so it is checked every 3 seconds; one being made every 15; a collected one not at all.
- **Silent nudges keep screens current.** Every stage move sends a data-only push after commit; the app also refreshes when it comes back to the front, because a nudge sent while it was in the background is not heard.
- Run a suite by its module (`apps.jobs.tests`), not its app (`apps.jobs`): `apps` has no `__init__.py`, so discovery crashes before any test runs.
- Read `git status` before committing, not just run it. An untracked file under `apps/` means that feature isn't in production, however green the tests are.
- Run a suite by its module (`apps.jobs.tests`), not its app (`apps.jobs`): `apps` has no `__init__.py`, so discovery crashes before any test runs.
- Read `git status` before committing, not just run it. An untracked file under `apps/` means that feature isn't in production, however green the tests are.
- `apps.jobs.tests` runs only `tests.py`. The jobs suite is several modules (`tests_steps`, `tests_final_check`, `tests_coordinator_api`, `tests_catalogue`); run them all by name.
- `CustomUser` is not Django's stock user: use `full_name`, not `get_full_name()`. Copy how existing code names a user before writing a new reference.
- Before importing a helper, find where it's defined (`def name`), not where it's used: a function-level import makes a name look available in a module that doesn't export it.
- PowerShell formats a whole paste with the first command's table columns, so later results can show as blank rows. Use `ForEach-Object { $_.FullName }` or run commands one at a time when outputs differ.
- Run an app's tests by module (apps.eye.tests), not by app (apps.eye): `apps/` has no __init__.py, so Django's discovery hits a None path.
- Anything cached must be cleared in setUp, or one test's answer leaks into the next.

## 4 November 2026

- **Railway's `${{shared.X}}` goes in the Value box, never the Name.** A variable
  named `${{shared.WHATSAPP_APP_SECRET}}` existed in the container holding the
  verify token, and settings read nothing. Check names and lengths, never values:
  `python -c "import os; print({k: len(v) for k, v in os.environ.items() if 'X' in k})"`
- **A shared variable reaches no service until the service references it,** and
  Railway stages variable changes until Deploy is clicked. Same container ID in
  the shell prompt = nothing redeployed.
- **The Railway container has no curl.** Use `python -c` with `requests`.
- **In PowerShell, `curl` is `Invoke-WebRequest`,** and `$ENV_NAME` is an empty
  local variable. Railway commands go in the Railway shell (`root@…:/app#`).
- **Meta's dashboard can be skipped.** An app access token is `app_id|app_secret`;
  `POST /{app_id}/subscriptions` sets the webhook and runs the verification,
  with no secret leaving the container. A read straight after may show `[]`;
  read again.
- **A check command must survive the empty case.** `E.objects.first().error`
  crashed on zero events and hid the answer ("nothing arrived").
- **Search the codebase for the behaviour before adding an app.** `communications`
  already had Conversation, Message, a webhook stub and notification signals.

  - **An untracked app-sized folder is probably a stray copy.** `apps/inventory/jobs/`
  was a byte-identical copy of `apps/jobs` (folders dated today, files dated months
  back). Compare every file by hash before deleting; never delete on a guess.

  - **The full suite is `.\run-tests.ps1`, never a retyped loop.** A hand-typed
  loop missed `test_*.py`, and inventory's 22 deduction tests sat outside every
  full run from March to November. A `tests.py` beside a `tests/` folder is dead:
  Python imports the folder.

- **A Find/Change whose Find is the anchor line ("put this under X") replaces X
  unless X is repeated in the Change.** `totalUnread` vanished that way, and the
  code meant to go under it landed inside a loop. Two runtime crashes, a clean
  build both times. For insertions, the Change must start with the anchor line;
  and a frontend change gets one look in `npm run dev` before it's pushed.

  - **Locally, `docker-compose build web` doesn't rebuild the worker.** A new
  package imported fine in web and was missing in the worker, where the
  assistant runs. After changing requirements: build both, recreate both,
  and import the package in each container.

  - **A multi-part edit where one part defines a name the others use fails
  quietly at runtime, not at import.** `Q` and then `HOLDING` were used
  but never defined; Python only noticed when the line ran. New constants
  and imports now go in by command, checked, before the edits that use them.
  - **A safety guard is judged on real conversations, not on the case it was
  written for.** "4 Octos replies in 10 minutes = bot" handed over the first
  real human order. Bots are fast, not busy: judge by seconds between
  messages. And any guard that can fire right after a hand-back must count
  only from the hand-back, or the hand-back silently undoes itself.

  - **Django's get_valid_filename('') raises, it doesn't return ''.** Anything
  naming files from outside input must guard the empty case first. Here every
  photo a customer sent on WhatsApp would have failed to save, because only
  documents carry a file name.

  - **Silence from a filtered test run is not a pass.** A run that passes says
  "Ran N tests" and "OK"; a filter that shows neither means the run died
  before testing. Never commit on an empty result: rerun with the tail
  (Select-Object -Last 40).

  - **Never build Python triple quotes inside a PowerShell double-quoted string.**
  The backtick escapes landed in views.py literally. Python text goes in a
  single-quoted here-string (@' '@), or uses a # comment instead.

  - **Long multi-block PowerShell pastes can silently not run.** Three steps of
  here-strings showed no error and changed nothing. For edits across several
  files, use one Python script run in the container: it prints what it did,
  per file, and can be deleted after.

- Never write HTML/text files with Windows PowerShell `Set-Content`/`Out-File` defaults (ANSI) — em dashes become "?". Save via the editor, or `-Encoding utf8`.

- Every command block starts with an explicit `cd` to the repo it's for — "from X" in prose isn't enough when several repos are open in one terminal.

- Run a single app's tests by module (`manage.py test apps.hr.tests`), not by app (`apps.hr`) — `apps/` is a namespace package and discovery from it crashes.

- Before Expand-Archive, check the prompt ends in the target repo — farhat-web's vite.config.js once landed in octos-web unnoticed. `git status` after every unzip catches files that shouldn't have changed.

- CORS origins are hard-coded in config/settings.py (CORS_ALLOWED_ORIGINS list), not a Railway variable — a new frontend needs a settings.py change and a push.

- Printing files in Windows PowerShell: use `Get-Content -Encoding UTF8 <file>`. Without it, UTF-8 characters (—, ─, ✓, emoji) print garbled (â”€, ðŸ“) and can swallow the rest of the output. The file itself is fine.

- Running tests: always name test MODULES (apps.spine.tests, apps.communications.tests_spine). Discovering by app label (apps.spine) crashes on the namespace package; discovering by path (apps/jobs) imports models as `jobs.models` and reports 2 fake loader ERRORs. Errors named `_FailedTest` are loader problems, not failing tests.

- Never set a default Content-Type on the axios client. axios picks JSON or multipart per request; a JSON default makes it convert FormData to JSON and silently drop every file (11 Nov 2026: inbox attachments never reached the server).
- Fix the root cause, not the symptom: a per-call header would have fixed one upload and left every other one broken.

- A test that reads the real clock (shop_open(), "now") is flaky: it passes or fails depending on the hour. Patch the time-dependent input in setUp. The brain tests failed at 18:40 and would have passed at 21:00.

## 10–13 November 2026: the spine, the counter, the cashier

### Before building
- Search for a concept before building it: "at the counter" was built twice (a COUNTER state beside the existing counter_until) and had to be merged.
- Test the platform's real behaviour before building on it: WhatsApp strips zero-width characters but keeps emoji variation selectors, which is what the signed QR rests on.
- Read the code before deciding: "Take balance" looked like a button and turned out to be a missing payment path (DEPOSIT_PAID could never become SETTLED).
- Keep one value per meaning: file_source, not a second intake field; one shop_state; one rule for "who a job is for" (jobs/services/labels.py); one way of describing items (jobs/services/item_lines.py).
- Share a calculation, never copy it: what should be in the drawer is CashierFloat.expected_now(), used by sign-off and My shift alike.

### Writing it
- Module-level code runs top to bottom: define a name (FILE) before the list that uses it (CASES).
- After hand-editing a list, check the count (27 exam cases became 26).
- A test must set up the situation it claims to test (the exam needed a real file).
- A receipt never shows arithmetic that does not add up: the sum line appears only when it equals the line total.
- A component file (.jsx) exports only components; a shared hook or query goes in its own .js file.
- Prefer derived state to setState inside an effect: work the value out while drawing.
- Additive changes to a shared serializer: add fields beside the old ones, never change what an existing field means for every screen.

### Checking it
- `python -m py_compile` checks syntax only: a removed name (Conversation.COUNTER) still fails at run time. Run the tests.
- `npm run build` does not catch a missing import (useEffect, MyShift): run `npx eslint <changed files>` before every frontend commit.
- Run tests by module, built from file names, not by app label.
- Read the whole function after a Find/Change: a leftover block after `return` is dead code.
- Test a script that edits or deletes code on a stand-in first: the panel-removal script matched the parameters' braces instead of the body's.
- `git status` before every commit, and read every line: two finished screens sat uncommitted for a day, and a new file once built locally but broke the deploy.
- Gate commits on the result: a pasted block runs every line after a failure, so tests failed once and the commit still pushed. `if ($LASTEXITCODE -eq 0) { git add …; git commit …; git push }`.

### Shells and tools
- Never run multi-line Python with nested quotes through `python -c` in PowerShell: write a .py file and run it.
- In git grep, options go before the pattern (`git grep -n -A 2 "x" -- path`).
- `PS C:\…>` is this computer; the live data is in the Railway shell (`railway ssh`, prompt `root@…:/app#`).
- The desktop app has no inspector: reproduce a crash in Chrome with F12 to read the error.
- A white page is an uncaught crash: roll back on Vercel first, then debug. Error boundaries now catch crashes in the BM and cashier portals and at the top of the app.

### Data
- A list endpoint that ignores a filter fails quietly: receipts/?job= returned the branch's newest receipt, and the job panel showed another job's receipt for weeks.
- Key rotation needs a grace period: signs printed before COUNTER_QR_SECRET existed still had to verify.

## 13 Nov 2026
- `QuerySet.update()` bypasses `save()`: `auto_now` and signals don't fire. Never date a change from `updated_at`; in data migrations set `updated_at` explicitly.
- Check for `(venv)` in the prompt before any `manage.py` command. Global Python has an unrelated `decouple`, so a missing venv shows up as "cannot import name 'config' from 'decouple'".
- `apps/` is a namespace package: dotted test labels need `-t .` (`manage.py test apps.hr -t .`).
- Models live in packages: search `apps\<app>\models\`, not `models.py`.
- `git archive` only sees committed work: commit (or check `git status`) before zipping code for review.
- A docstring is not proof code runs: grep for callers (`carry_forward_pending_jobs` was never called).
- Read a diff before `git restore`: discarded work is gone.
- Run `git status` on its own; chained with `add` and `commit` it can't stop anything.
- Changing a Railway variable redeploys the current deployment: check Deployments for the active commit (and wait for the build) before debugging.
- Don't give an existing field a second meaning; add the meaning where it belongs.

## 14 Nov 2026
- When sending a new file, always send the copy-from-Downloads command with it. Downloaded files don't move themselves; three runs failed on files still in Downloads.
- Before removing a function, search for every reference to it, including `mock.patch('...name')` strings in tests. Removing `receivers._queue` broke two test files my search missed.
- When one Find/Change replaces several occurrences, list each location and give a check command (`Select-String`) that counts them. A Replace All plus a second edit left `halt`'s code inside `verify`.
- Old tests that encode old behaviour get updated to the new rules, not worked around in the code.

- Tests must never read the real calendar: pin "now" to a fixed weekday (as tests_attendant_signoff does). On Sunday 15 Nov, 16 jobs tests failed only because the branch is closed on Sundays.

- A FileField's column holds 100 characters by default: keep stored file names short (Octos keeps 50 + extension) and the customer's real name in its own field. A 100-character PDF name silently never saved (15 Nov).
## 23 Nov 2026
- In a PowerShell move loop, work out each file's destination inside the loop (`$target = Join-Path ...`) and stop the loop if it comes out empty. A failed `Join-Path` left an old `$dest` behind, and 20 files overwrote print-octos/src/partners/usePartner.js.
- A fix for "customer X wasn't served" must cover every way a customer reaches us: by phone number, and by a WhatsApp username with no number. The thank-you only looked chats up by phone, so five username customers were never thanked.

## 25 Nov 2026
- Test a new Octos tool the way Octos calls it, in order (prepare_order, then pay_at_counter), not only the service on a state set up by hand. be21a's tests built AWAITING_PAYMENT orders, so nobody saw that a freshly prepared (DRAFT) order was refused at the counter.

## Delays in round numbers are a timeout until proven otherwise (27 Nov 2026)
Files opened at 62 and 124 seconds. On 26 Nov I blamed the 60-second retry and
shortened it (be21h); the delays stayed exactly the same, because the minute was
the download's own timeout (TIMEOUT * 3, used for connecting and reading alike)
spent on an address that never answered. Rule: when a delay lands on a round
number, list every timeout and countdown on that path before changing any, and
give connecting its own short timeout (a connection opens in seconds or never).

## A swallowed import error hides a feature that never ran (3 Dec 2026)
InvoiceService made every invoice's PDF inside try/except, importing the builder from
finance/api/views, where it no longer lived. The ImportError was logged and swallowed,
so no invoice ever got its PDF and nobody knew. Same week: a later commit quietly
dropped the 18 Nov ?job= filter its own test covered. Rule: a try/except around a
side effect catches the side effect's failures, never an import; and run the module's
existing tests before committing a change to the file they cover.

## A C library used from two threads at once killed the server (10 Dec 2026)
Counting a folder of files sent two at a time; each request read its PDF with
pypdfium2 in its own thread. PDFium is not thread-safe: two reads at once corrupted
its memory ("double free or corruption") and killed the whole process, so both
uploads failed while one at a time worked. My tests sent files one by one, and my
browser check used tiny PDFs that finished before they overlapped. Rule: before
using a native library (PDFium, LibreOffice, image codecs) in a request, check
whether it is thread-safe; if not, put it behind one lock per process, and test it
from several threads at once with real-sized files.

## A copy that crosses the ocean, and a control that shows nothing (10 Dec 2026)
Making a job from a folder of files was slow: each held file was downloaded from R2
(Western Europe) and uploaded again, one after another, inside the request. Locally
the disk made it instant, so I never saw it. Rule: when a file moves from one record
to another in the same bucket, move the name, not the bytes; and time anything that
touches storage per file against the real bucket's distance, not local disk.
Same day: "For all files" needed a second press on Apply, and the rows only said
"Usual paper", so Khofi saw nothing change. Rule: a choice for everything applies
as it is made, and each row shows the result by name.

## Read Octos's own decision log before guessing (11 Dec 2026)
Reading the week's chats, I guessed the 40-minute answers came from the "being read"
wait or a busy worker. Octos's AssistantRun reasons showed the real cause in one
line: "a person has taken over this conversation" on every message until the
30+10-minute take-back. Rule: for any "why did Octos say / not say X", pull the
AssistantRun reasons for that chat first; they name the rule that fired.

## A minute exactly is a timeout, not slowness (11 Dec 2026)
Customers' files took 2s, 62s or 124s to be ready, nothing in between, whatever
their size. On 26-27 Nov I shortened WhatsApp's download timeouts for the same
pattern and it stayed. Timing each step on the server showed WhatsApp hands a file
over in under half a second: the minute was the R2 client's own default (60s to
connect, 60s to hear back, then retry). Rule: when waits cluster at exact multiples
of a number, find every client with that default timeout on the path, including
libraries we never configured (boto, redis, smtp), and time each hop live before
changing anything.

## Two file names that differ only in capitals (11 Dec 2026)
I added fromFiles.js beside FromFiles.jsx. Linux keeps them apart, so my build passed;
Windows sees one name, so `import FromFiles from './FromFiles'` found the .js file and
Khofi's build failed. Rule: never name two files in one folder alike but for case or
extension; Khofi builds on Windows.

## Pictures in a delivery never arrived, and 2>/dev/null hid it (14 Dec 2026)
be22d sent 24 files; the 12 emoji PNGs opened as previews and never reached Downloads,
so the commit had 12 files and `manage.py check` passed. The card couldn't be drawn,
and `whatsapp_templates --submit 2>/dev/null` stopped silently at year_end_card. Behind
it sat a second bug: the button's link reused the name `base`, Meta's address, so the
card would have been posted to the card site. Rules: send pictures and other binaries
as attachments, and have the PowerShell count the files it expects before it commits;
when a command's output ends early, run it once without 2>/dev/null; never reuse a
variable name inside a loop that still needs it; test a management command end to end
against a fake API, checking where it sends, not only what.

## Khofi's computer can't run the tests (14 Dec 2026)
I gated be22e's commit on `manage.py test`; his settings point at the Docker host `db`,
so the tests couldn't start and the commit didn't happen. Rule: his PowerShell gates on
`manage.py check` (backend) and `npm run build` (web); tests run here before delivery.

## Checked the wrong console, and a recovery that wasn't an alert (20 Dec 2026)
The new Anthropic key went on web but not the worker. My checks ran in the web console,
so they passed while the worker, which answers every chat, kept failing on the old key
for a day. Rule: anything about Octos's replies or scheduled work is checked in the
**worker** console, and its variables go on web and worker (beat too for schedules).
Then "Octos is answering again" went out as an ANSWER, but the owner's line only keeps
URGENT messages in mind as alerts, so a minute later Octos told him the credit had run
out. Rule: a message that ends an alert is sent as the same kind as the alert, and a
test reads boss._recent_alerts to prove Octos sees it.
