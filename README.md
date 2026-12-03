# Job Application Tracker

A local job application tracker for job seekers in Malaysia. Built with Streamlit, SQLite and pandas. All data stays on your machine.

![Dashboard](docs/dashboard.png)

## Features

- Editable table with status dropdown and colored rows
- Dashboard with KPIs, weekly trend, pipeline and stale applications
- Filters by status, company and location, plus search
- Sync from JobStreet, Hiredly, MauKerja and LinkedIn by copy and paste
- Import from Excel, CSV or Google Sheets with column mapping
- Duplicate protection on position and company
- Export to Excel or CSV

## Quick start

Requires Python 3.10 or newer.

```bash
git clone <your-repository-url>
cd job-tracker
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

The app opens at `http://localhost:8501`. The database `applications.db` is created on first run.

## Usage

**Sync from a job portal**
1. Open your applied jobs page (JobStreet, Hiredly, MauKerja or LinkedIn *My Jobs → Applied*).
2. Press Ctrl+A, then Ctrl+C.
3. Paste into the **Sync** tab and click **Import / update**.

**Import a spreadsheet**
Use the **Import file/Sheet** tab. Upload a `.xlsx`, `.xls` or `.csv` file, or paste a Google Sheets link (shared as "Anyone with the link can view"), then check the column mapping. Try `sample.csv`.

**Edit and delete**
Edit cells in the **Edit** tab and click **Save changes**. Tick the `delete` column to remove rows. **Danger zone** deletes all records.

## Status colors

| Status | Color |
|---|---|
| None | none |
| Applied | light blue |
| Viewed | yellow |
| Interview | orange |
| Offer | green |
| Reject or Expired | dark red |

## Project structure

```
job-tracker/
├── app.py            User interface
├── db.py             SQLite access
├── importer.py       File import and portal parsers
├── requirements.txt
├── sample.csv
├── docs/dashboard.png
└── .streamlit/config.toml
```

## Notes

- Single user, no authentication.
- Duplicates are matched on position and company, ignoring case.
- Portal parsers were written against sample pages and may need updating if a portal changes its layout.

## License

MIT. See [LICENSE](LICENSE).