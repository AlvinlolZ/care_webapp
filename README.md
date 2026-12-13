# CARE Cruise – run the web app on your computer


This guide takes you from a fresh download to the CARE Cruise website running at **http://localhost:8000**. It takes about 10 minutes.

The website has two parts:

- **Customer site** (http://localhost:8000): passengers search cruises, book staterooms, pay and manage their trips.
- **Admin portal** (http://localhost:8000/admin): staff manage trips, ports, rates, staterooms, venues, packages, passengers, bookings and payments.

---

## What you need first

| Software | Version | Check it with |
|---|---|---|
| **MySQL Server** | 8.0 or newer, running on `localhost`, port `3306` | `mysql --version` |
| **Python** | 3.9 or newer | `python3 --version` |

> **Use real MySQL 8, not MariaDB.** XAMPP ships MariaDB, and the database script uses MySQL 8 features that MariaDB doesn't have. If you installed MySQL for Part 1 of the project, you already have the right one.

The app connects as MySQL user **`root` with no password**. If your root user has a password, see [Step 4](#step-4--start-the-website).

---

## Step 1 – Open a terminal in the project folder

Open **Terminal** on a Mac (or **Command Prompt** on Windows) and go to the `care_webapp` folder:

```bash
cd "path/to/Group Project/CARE/care_webapp"
```

Tip: on a Mac you can type `cd ` (with a space) and drag the `care_webapp` folder into the Terminal window to fill in the path.

## Step 2 – Make sure MySQL is running

```bash
mysql -u root -e "SELECT VERSION();"
```

If you see a version number such as `8.0.x`, MySQL is running. If you get "Can't connect", start it:

- **Mac (Homebrew):** `brew services start mysql`
- **Mac (installer from mysql.com):** System Settings → MySQL → Start MySQL Server
- **Windows:** Services → **MySQL80** → Start

## Step 3 – Load the database

Run the one setup script:

```bash
mysql -u root < sql/part2_app.sql
```

(If your root user has a password, use `mysql -u root -p < sql/part2_app.sql` and type it when asked.)

It finishes with the line `Part 2 objects created`. It builds the whole `pds` database: the Part 1 tables, all the sample data, and the Part 2 login, view and procedure objects. Everyone on the team who runs it gets exactly the same data.

> Running this script again **resets the database** to the original sample data. Any bookings or edits you made are deleted.

## Step 4 – Start the website

Do this once, to create an isolated Python environment and install the libraries:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Then start the server:

```bash
uvicorn app.main:app --reload --port 8000
```

When you see `Uvicorn running on http://127.0.0.1:8000`, the website is up. Leave this window open while you use the site.

**If your MySQL root user has a password**, start the server like this instead:

```bash
CARE_DB_PASSWORD=yourpassword uvicorn app.main:app --reload --port 8000
```

(Windows Command Prompt: `set CARE_DB_PASSWORD=yourpassword` first, then the normal `uvicorn` command.)

## Step 5 – Open it in your browser

- Customer site: **http://localhost:8000**
- Admin portal: **http://localhost:8000/admin**

Sign in with one of the test accounts below.

---

## Test accounts

| Who | Where to sign in | E-mail | Password |
|---|---|---|---|
| **Staff admin** (J. Rivera) | http://localhost:8000/admin | `admin@care.example` | `Admin#2026` |
| **Customer** Noah Williams | http://localhost:8000 | `noah@example.com` | `Cruise#2026` |
| **Customer** Liam Garcia | http://localhost:8000 | `liam@example.com` | `Cruise#2026` |

Noah has three booked trips (travel groups 100001, 100015 and 100029). Liam has one (group 100002). A customer account cannot open the admin portal, and the admin account cannot sign in on the customer site.

### Things to try

**As Noah (customer):**

1. **Cruises:** search for a sailing, then click **View sailing**.
2. Pick a stateroom type, then click rooms marked **Available** until all guests are covered, then **Continue to review**.
3. Fill in the guests and tick some add-ons, then **Confirm booking**.
4. **Checkout:** choose a payment method and pay.
5. **My Trip:** switch between travel groups, see the fare breakdown and payment history, open a receipt, and use **Edit guests & add-ons**.
6. **Onboard:** filter the ship's restaurants and activities.

**As the admin:**

1. **Dashboard:** sailings, money received, data checks and recent payments.
2. **Groups & bookings:** find the booking you just made as Noah.
3. Any page in the left menu: add, edit and delete records.
4. The search bar at the top finds passengers, groups and trips.

---

## Stopping and restarting

- **Stop the website:** press `Ctrl + C` in the terminal running uvicorn.
- **Start it again later:**
  ```bash
  cd "path/to/Group Project/CARE/care_webapp"
  source .venv/bin/activate          # Windows: .venv\Scripts\activate
  uvicorn app.main:app --reload --port 8000
  ```
- **Reset all data:** run Step 3 again.

---

## Troubleshooting

| What you see | What to do |
|---|---|
| A **"Database error"** page, or `Can't connect to MySQL server on 'localhost'` in the terminal | MySQL isn't running. Start it (Step 2). |
| `Access denied for user 'root'@'localhost'` | Your root user has a password. Start the server with `CARE_DB_PASSWORD=...` (Step 4). |
| `Unknown collation: 'utf8mb4_0900_as_cs'` when loading the SQL | You're on MariaDB (XAMPP). Install MySQL 8. |
| `Table 'pds.XAA_USER' doesn't exist`, or sign-in fails for the test accounts | The setup script wasn't run, or stopped early. Run Step 3 again. |
| `command not found: uvicorn` | The Python environment isn't active. Run `source .venv/bin/activate` (Windows: `.venv\Scripts\activate`). |
| `Address already in use` | Port 8000 is taken. Stop the other program, or use `--port 8001` and open http://localhost:8001. |
| A **"Form expired"** page | The page sat open too long or you signed in elsewhere. Go back, reload and try again. |
| **"Too many failed attempts"** | Five wrong passwords lock that login for 5 minutes. Wait, or restart the server. |

### Connection settings

You only need these if your MySQL isn't the default. Set them before `uvicorn`:

| Variable | Default |
|---|---|
| `CARE_DB_HOST` | `localhost` |
| `CARE_DB_PORT` | `3306` |
| `CARE_DB_USER` | `root` |
| `CARE_DB_PASSWORD` | *(empty)* |
| `CARE_DB_NAME` | `pds` |

For how the app is built and how it works inside, see [`HOW_IT_WORKS.md`](HOW_IT_WORKS.md).

For GitHub Actions test coverage, manual releases and optional automatic deployment to EC2, see [CARE tests and EC2 releases](docs/deployment.md).
