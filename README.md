# Expense Tracker

Compare monthly spending, review transactions and keep your own merchant rules.
Run the Streamlit dashboard on your computer. Import statements without giving
the app bank credentials. Local AI through Ollama is optional.

## Try it with sample data

Download or clone the project, open a terminal in its folder and use a virtual
environment. The app was tested on macOS with Python 3.14. Installation needs
an internet connection and a compatible SQLCipher wheel for your platform.

### macOS and Linux

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python start.py --demo
```

### Windows PowerShell

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe start.py --demo
```

Open [the demo](http://localhost:8502) if it doesn't open automatically.
Try **Compare months** for January and February. Click **Spent** to check the
transactions behind a total. The demo uses 18 invented transactions and a
temporary database. Never upload personal statements in demo mode.
Stop the server with Ctrl+C. Demo edits disappear on normal shutdown.

## Use your own statements

After setup, run the launcher for your system from this folder.

| System | Launcher |
| --- | --- |
| macOS | Double-click `Start Expense Tracker.command` or run `sh "Start Expense Tracker.command"` |
| Linux | Run `sh start.sh` |
| Windows | Double-click `Start Expense Tracker.bat` |

You can also run `start.py` with the virtual environment's Python without
`--demo`. Open [your local dashboard](http://localhost:8501). Stop any other
tracker using the same port before launching. Keep the terminal open while using the app.

1. Open **Import settings** on the welcome screen or under **Statements**.
   Set the statements folder and enter comma-separated household names if needed.
   The default is **Me**. If you use Amex for savings, you can opt in to treating
   outgoing Amex transfers as savings. Save your settings.
2. Drop a CSV or supported text-based PDF into **Statements**, or put files in
   the statements folder and click **Import new files**. Keep exports elsewhere.
   Try a single file first. PDF layouts vary and scanned images may require a CSV.
3. Check account assignments, payment signs and totals against the original.
   Use **Transactions** to correct labels. **Remember** applies a merchant rule to
   matching transactions. Direct edits take priority.
4. Compare calendar months using the dashboard. **Money in** counts checking
   deposits. **Income generated** tracks payroll deposits. **Spent** accounts
   for refunds and excludes transfers and investments. Check classifications
   before relying on any totals.

### Teach the tracker a new PDF layout

If a text PDF fails the built-in parsers, find the file under **Statements**
and click **Learn layout**. With Ollama running, choose a downloaded model
and select **Suggest layout**. This works independently of AI categorization.

1. Check account type, date order, amount signs and the running balance column.
2. Compare the row count, dates, descriptions and both totals with the PDF.
   Correct the dropdowns if needed. If any transaction is missing, cancel
   and use a CSV. A matching balance alone cannot prove every row was read.
3. Click **Confirm and save layout**, then select the owner and import as usual.

Matching PDFs reuse the approved layout locally, even with Ollama offline.
For a matching unimported file, expand **Saved PDF layout** to review the
rows or forget the layout. Changes to headings can require another review.

The layout reader expects an issuer heading, column names and single-line
transactions starting with numeric dates. Amounts need two decimal places.
It handles signed amounts, CR/DR markers, and separate debit and credit
columns with explicit zeros or dashes. Scans, wrapped rows, missing columns
and some bank-specific formats need a CSV. A failed Discover check stays blocked.

### Optional local AI

Start Ollama with a locally installed chat model. Open **Ask AI**, pick a
local model and try “How much did I spend on groceries in February?”
Check answers against the transaction list. The model can misinterpret requests.
Merchant classification is a separate option in **Import settings**.
If you skip Ollama, the dashboard, import rules and manual edits still work.

### Storage and development

The ledger, settings and personal rules are local. New ledgers use ordinary
SQLite by default. Read [SECURITY.md](SECURITY.md) before importing real data.
Removing a source file alone leaves imported rows in the database.

Run tests with `.venv/bin/python -m pytest -q` on macOS or Linux and
`.\.venv\Scripts\python.exe -m pytest -q` on Windows. Use synthetic fixtures
for contributions. The project is available under the [MIT License](LICENSE).

### Continuous integration

GitHub Actions runs the full pytest suite on Ubuntu with Python 3.14 for
every pull request and push to `main`. Tests use synthetic data and require
no running Ollama server. See **Checks** on a pull request for results.
