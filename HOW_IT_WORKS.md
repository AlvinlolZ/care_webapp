# How the CARE Cruise web app is built and how it works

This document explains the design of the Project Part 2 web application: the technology, how a request travels through the code, what was added to the Part 1 database, how each part of the site works, and the security controls. To get the app running, see [`README.md`](README.md).

---

## 1. Overview

CARE Cruise is a **server-rendered web application**: the server builds every page as HTML and sends it to the browser. There is no separate front-end app and no JSON API.

It has two parts, built from the team's two Figma prototypes:

| Part | URL | Who uses it | Figma prototype |
|---|---|---|---|
| Customer site | `/` | Passengers with a CARE account | *CARE Cruise – Booking Prototype* |
| Admin portal | `/admin` | CARE staff | *CARE Admin – Complete Operations Prototype* |

Both parts share one MySQL database (`pds`), built from the Part 1 design.

## 2. Technology

| Layer | Technology | Why |
|---|---|---|
| Web framework | **FastAPI** (Python), run by **Uvicorn** | Simple routing, clear request handling, runs locally with one command |
| Page templates | **Jinja2** | HTML templates with automatic escaping (protects against XSS) |
| Database | **MySQL 8** | The Part 1 database, with its CHECK constraints and triggers |
| Database driver | **PyMySQL** | Sends parameterized queries and calls stored procedures |
| Passwords | **bcrypt** | Slow, salted password hashing |
| Sessions | Starlette `SessionMiddleware` (**itsdangerous**) | Signed session cookie |
| Styling | Plain CSS (`customer.css`, `admin.css`) | Matches the Figma look without a CSS framework |
| JavaScript | One small file (`app.js`) | Only small conveniences; every page works without it |

## 3. Folder structure

```
care_webapp/
├── README.md               how to run it
├── HOW_IT_WORKS.md         this document
├── requirements.txt        Python libraries
├── sql/
│   └── part2_app.sql       builds the whole database (Part 1 schema + data + Part 2 objects)
└── app/
    ├── main.py             creates the app: middleware, security headers, error pages
    ├── db.py               database connection, queries, transactions, deadlock retry
    ├── security.py         passwords, sessions, roles, CSRF, input validation, template filters
    ├── queries.py          read-only SQL shared by both parts (trips, rooms, rates, balances…)
    ├── routes_customer.py  every customer page
    ├── routes_admin.py     every admin page, including the generic table screens
    ├── crud_config.py      the list of admin tables, their fields and business-rule checks
    ├── templating.py       sets up Jinja2
    ├── templates/
    │   ├── customer/       customer pages (login, search, sailing, review, checkout, trips…)
    │   ├── admin/          admin pages (login, dashboard, groups, table list, table form…)
    │   └── error.html      shared error page
    └── static/
        ├── css/            customer.css, admin.css
        └── js/app.js       auto-submit dropdowns, confirm before delete, print receipt
```

## 4. How a request is handled

When a browser asks for a page, for example `GET /trips`:

```
Browser
  │  HTTP request + care_session cookie
  ▼
Uvicorn ─▶ FastAPI app (main.py)
  │   1. SessionMiddleware reads and verifies the signed session cookie
  │   2. The route function runs (routes_customer.py or routes_admin.py)
  │        ├─ require_customer / require_admin: is someone logged in, with the right role?
  │        ├─ for a form POST: checked_form() verifies the CSRF token
  │        ├─ input is validated (security.py: clean_text, clean_int, clean_date …)
  │        └─ the database is queried through db.py (always with %s parameters)
  │   3. A Jinja2 template turns the data into HTML (all values auto-escaped)
  │   4. Middleware adds the security headers (CSP, X-Frame-Options …)
  ▼
Browser receives the HTML page
```

Form submissions follow the **Post/Redirect/Get** pattern. After a successful POST, the app saves a short message in the session (a "flash" message) and redirects. Reloading the page then never submits the form twice.

Errors are handled centrally in `main.py`:

| Situation | What happens |
|---|---|
| Not logged in | Redirect to the right login page |
| Wrong role | "Not allowed" page |
| Missing or invalid form token | "Form expired" page |
| Missing record or page | "Page not found" |
| Database error | Friendly message. The SQL and its details go only to the server log. |

## 5. The database

### 5.1 Part 1 design (unchanged)

The Part 1 schema has 16 `XAA_` tables: trips, port stops, ports, rates, staterooms, room types, venues (supertype) with activities and restaurants (subtypes), packages, passengers, travel groups, bookings, guests, purchases and payments. It keeps all of its CHECK constraints and the subtype triggers.

The sample data from `generator.sql` is included unchanged. It contains 20 trips, 280 travel groups, 560 bookings, 1,040 passengers, 3,880 package purchases and 560 payments.

### 5.2 What Part 2 added (`sql/part2_app.sql`, Section C)

| Object | Type | Purpose |
|---|---|---|
| `XAA_USER` | New table | Login accounts: e-mail, bcrypt `PASSWORD_HASH`, `USER_ROLE` (`CUSTOMER`/`ADMIN`), link to `XAA_PASSENGER`, `IS_ACTIVE`, `LAST_LOGIN`, `CREATED_AT`, `UPDATED_AT`. It has CHECK constraints, and every column has a comment. |
| `XAA_TRAVEL_GROUP.BOOKED_BY` | New column (FK to `XAA_USER`, optional) | The customer account that made and manages the booking |
| `XAA_BOOKING.BOOKING_ID` | Changed to `AUTO_INCREMENT` | So the app can number new bookings safely |
| `XAA_V_GUEST_CHARGE` | View | Room charge per guest |
| `XAA_V_PURCHASE_CHARGE` | View | Charge per package purchase |
| `XAA_V_GROUP_BALANCE` | View | Rooms, guests, room total, package total, billed and paid per travel group |
| `XAA_V_USER_PUBLIC` | View | User accounts **without** the password hash |
| `XAA_SP_RECORD_PAYMENT` | Stored procedure | Records a payment (see 7.4) |
| `XAA_SP_UPDATE_GUEST_DETAILS` | Stored procedure | Updates a guest's name, date of birth and gender |
| 3 demo accounts | Data | 1 admin and 2 customers (see the README) |

### 5.3 Pricing rules (calculated in the views, not in Python)

- **Nights** = calendar days between sailing out and docking (`DATEDIFF`).
- **Room fare** per guest = the trip's rate for that room's type and location × nights. Guests **under 5** on the sailing date pay no room fare.
- **Package** = price × nights for *Per Night* packages, or the price once for *Per Trip* packages, per guest who buys it.
- **Billed** = all room fares + all packages. **Balance** = billed − payments.

Because these rules live in the database views, the customer pages, admin pages and stored procedure always use the same numbers. They match all 280 groups in the sample data to the cent.

## 6. The customer site

All customer pages require a signed-in customer (`require_customer`).

| Page | URL | What it does |
|---|---|---|
| Sign in | `/login` | E-mail and password. Staff accounts are sent to the admin portal. |
| Cruises (step 1) | `/` | Search upcoming sailings by start port, end port, month, trip type (round trip / one way) and number of guests. Shows stops, lowest nightly rate, staterooms left, and whether the group fits. |
| Sailing (step 2) | `/sailing/{trip}` | Itinerary (departure, numbered stops, arrival); embarkation port, airport and parking; the rate grid by room type × location. Clicking room cards selects rooms; a bar shows how many guests are covered. |
| Review (step 3) | `/book/{trip}` | One form per guest: name, date of birth, gender, room assignment and add-on packages. Guest 1 can be "me", the signed-in passenger. Contact details default to the account holder's. |
| Checkout (step 4) | `/trips/{group}/checkout` | Rooms, guests and fare breakdown. Pays the balance by Credit Card or Bank Transfer. |
| My Trip | `/trips` | Upcoming/completed tabs, totals for the account, a travel-group selector, rooms & guests, fare breakdown, balance due and payment history. |
| Receipt | `/trips/{group}/receipt/{payment}` | Printable receipt for one payment |
| Edit guests & add-ons | `/trips/{group}/addons` | Change guests' names, date of birth and gender (through the stored procedure) and their packages, until the ship sails |
| Onboard | `/onboard` | All 40 venues with deck, hours, services and minimum age; filters for venue type, meals, alcohol, open 24 hours and no age limit; 10 per page |

**How the room picker works without JavaScript:** the chosen rooms are kept in the page address (`?rooms=1029,1030`). Each room card is a link to the same page with that room added or removed. The server re-checks every room against the database on every request, so a room that someone else just booked silently drops out of the selection.

**Who sees which booking:** a travel group belongs to the account in its `BOOKED_BY` column. Each page that shows a group first checks that `BOOKED_BY` is the signed-in user. If not, it answers "not found", the same as for a group that doesn't exist, so other customers' group numbers can't be discovered.

## 7. How a booking is made safely (transactions)

### 7.1 Before touching the database

The review form is validated completely first:
- names and dates are valid;
- every guest is assigned to one of the chosen rooms;
- no room has more guests than beds;
- every room has at least one guest;
- at least one guest is 18 or older;
- each package's minimum age is met on the sailing date.

### 7.2 One transaction (`READ COMMITTED`)

```
1. SELECT the trip … FOR SHARE                  → it still exists and hasn't sailed
2. SELECT the chosen staterooms … ORDER BY ROOM_NO FOR UPDATE
                                                 → locks those rooms
3. Re-check: is any chosen room already booked on this trip?
                                                 → if yes, stop with a clear message
4. Is the account holder already a guest on this trip?  → if yes, stop
5. INSERT the travel group (BOOKED_BY = this account)
6. INSERT one booking per room
7. INSERT new passengers for the other guests, then the guests and their package purchases
COMMIT
```

If anything fails, the whole transaction is rolled back and nothing is half-saved.

### 7.3 Preventing double booking and deadlocks

- **Double booking:** two customers who choose the same room both wait at step 2. The first one commits. The second then sees the room as taken at step 3 and is told to pick again. In testing, six customers booking the same room at the same moment produced **exactly one** booking.
- **Deadlocks:** every transaction locks rooms in the same order (lowest room number first), which avoids the usual cause of deadlocks.
- **Automatic retry:** if MySQL still reports a deadlock (error 1213) or a lock timeout (1205), `db.run_with_retry` rolls back and retries up to 3 times. The lock wait is capped at 10 seconds.

### 7.4 Payments (`XAA_SP_RECORD_PAYMENT`)

The customer checkout and the admin **Payments → New** both call the same stored procedure. It:
1. starts a transaction and locks the travel group row;
2. accepts only *Credit Card* or *Bank Transfer*;
3. rejects zero or negative amounts, and anything larger than the balance due (read from `XAA_V_GROUP_BALANCE`);
4. inserts the payment, returns the new payment ID and commits.

Because the group row is locked, two payments made at the same time cannot both pass the balance check.

### 7.5 Editing guests & add-ons

This also runs in one transaction:
1. lock the group;
2. update each guest through `XAA_SP_UPDATE_GUEST_DETAILS`;
3. replace the group's package purchases;
4. read the new total from the view.

If the change would bring the total below what was already paid, the transaction is rolled back.

## 8. The admin portal

All admin pages require a signed-in admin (`require_admin`).

### 8.1 Pages

| Menu item | What it shows |
|---|---|
| **Dashboard** | Upcoming sailings and the next departure; guests booked; payments received vs billed; outstanding balance. Also: the next six sailings with a "% paid" bar; four **data checks** (port stops outside trip dates, packages below minimum age, a stateroom booked twice on one trip, overlapping trips); and the latest payments, filterable by method. |
| **Trips & stops** | Trips (route, dates, nights, stops, groups, guests) and port stops |
| **Ports**, **Rates**, **Packages**, **Passengers**, **Payments** | One table each |
| **Staterooms & types** | Staterooms and room types |
| **Venues** | All venues, activities and restaurants |
| **Groups & bookings** | Every travel group with total, paid and balance; search by group ID or guest name and filter by sailing. The selected group shows its room assignments, each guest's packages, the financial summary and who booked it. Tabs lead to travel groups, bookings, guests and package purchases. |
| **Search bar** (top) | Finds passengers by name, e-mail or ID; groups by ID; trips by ID or city |

### 8.2 One engine for every table (`crud_config.py`)

Instead of 16 hand-written sets of pages, each table is **described once** in `crud_config.py`:
- its name and primary key, and whether the key is auto-numbered;
- its form fields, with the type, limits and choices for each;
- for foreign keys, the dropdown options;
- the columns to list and the columns to search;
- an optional **business-rule check**.

`routes_admin.py` then provides the same five screens for every table: **list** (search, filter, 25 per page), **new**, **create**, **edit/update** and **delete**.

Composite keys (for example `XAA_RATE`: trip + room type + location) work the same way. Key fields can be set when creating a record but are read-only when editing.

### 8.3 Business rules the database can't enforce alone

These checks run inside the same transaction as the save, after locking the rows involved:

| Table | Rule |
|---|---|
| Trips | Start must be before end, and a trip must not overlap another (CARE has one ship) |
| Port stops | Arrival and departure must fall inside the trip's dates |
| Bookings | The room must not already be booked by another group on the same trip |
| Guests | The room must not be full, and the passenger must not already be on this trip |
| Package purchases | The guest must be in that booking and old enough for the package |
| Venues | 24-hour venues have no opening times; other venues must have both |
| Payments | New payments go through `XAA_SP_RECORD_PAYMENT` |

All other rules come from the Part 1 CHECK constraints and triggers. Their errors are shown as readable messages, for example: "This record is still used by other records, so it cannot be deleted or changed."

## 9. Security controls

| Threat | Protection | Where |
|---|---|---|
| **SQL injection** | Every value is sent with `%s` placeholders, never pasted into SQL. Table and column names come only from lists in the code (`crud_config.py`, the venue filter list), never from the browser. Search text is escaped for `LIKE`. | `db.py`, all routes |
| **Cross-site scripting (XSS)** | Jinja2 escapes every value it prints (`<script>` is shown as text). A Content-Security-Policy allows scripts only from the site's own files and forbids inline scripts. Name and address fields reject characters such as `< > { } ; $`. | `security.py`, `main.py` |
| **Cross-site request forgery (CSRF)** | Every form carries a random per-session token, compared in constant time. A POST without it is refused. | `security.checked_form` |
| **Stolen passwords** | Only bcrypt hashes (cost 12) are stored. The view `XAA_V_USER_PUBLIC` never exposes them. | `security.py`, SQL |
| **Password guessing** | 5 wrong passwords lock that e-mail for 5 minutes. The error never says whether the e-mail exists. | login routes |
| **Session theft / fixation** | Signed, HttpOnly, SameSite=Lax cookie that expires after 2 hours. The session is cleared and recreated at login. Logout is a POST with a CSRF token. | `main.py`, `security.start_session` |
| **Unauthorized access** | Customer and admin roles are separate. Customers can only open groups they booked (otherwise "not found"). Deactivated accounts are signed out. | `require_customer`, `require_admin`, `_owned_group` |
| **Clickjacking and other browser attacks** | `X-Frame-Options: DENY`, `frame-ancestors 'none'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `Permissions-Policy` | `main.py` |
| **Open redirects** | The "return to page" after login only accepts addresses on this site | `security.safe_next` |
| **Information leaks** | Error pages never show SQL or stack traces (those go to the server log). The API docs pages are switched off. | `main.py` |
| **Concurrency** | Transactions, row locks in a fixed order, and deadlock retry (section 7) | `db.py`, booking and payment code |

## 10. Small JavaScript (`app.js`)

The site works fully without JavaScript. The one script file only adds conveniences:
- the travel-group dropdown on My Trip switches as soon as you pick a group;
- **Delete** buttons in the admin portal ask for confirmation;
- **Print receipt** opens the print dialog;
- on the review page, ticking "This guest is me" hides guest 1's form fields.

It is loaded as a separate file because the Content-Security-Policy blocks inline scripts.
