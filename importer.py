"""Reading, column mapping and cleaning of external spreadsheet data."""
from __future__ import annotations

import difflib
import io
import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from db import STATUSES

FIELDS = ["position", "company", "location", "status", "notes", "job_url"]
REQUIRED = ["position", "company"]
SYNONYMS: dict[str, list[str]] = {
    "position": ["position", "job title", "title", "role", "job", "job position"],
    "company": ["company", "employer", "organization", "organisation", "firm"],
    "location": ["location", "city", "place", "region", "office"],
    "status": ["status", "stage", "progress"],
    "notes": ["notes", "note", "comments", "comment", "remarks"],
    "job_url": ["job url", "url", "link", "job link", "posting", "job_url"],
}
STATUS_ALIASES = {
    "reject": "Reject or Expired", "rejected": "Reject or Expired", "expired": "Reject or Expired",
    "reject expired": "Reject or Expired", "interviewing": "Interview", "interviewed": "Interview",
    "view": "Viewed", "apply": "Applied", "offered": "Offer",
}
ROW_NUM_HEADERS = {"", "#", "no", "num", "number", "index", "row", "unnamed 0", "sr no", "s no", "id", "nr"}


class ImportError_(Exception):
    """User-facing import problem."""


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s).lower()).strip()


_STATUS_LOOKUP = {_norm(s): s for s in STATUSES} | STATUS_ALIASES


def normalize_status(value: Any) -> tuple[str, bool]:
    """Map a raw value to an allowed status. Returns (status, recognised)."""
    key = _norm(value)
    if not key:
        return "None", True
    if key in _STATUS_LOOKUP:
        return _STATUS_LOOKUP[key], True
    return "None", False


# ---------- Readers ----------
def _finish(df: pd.DataFrame) -> pd.DataFrame:
    df = df.dropna(how="all")
    df = df.loc[~(df.astype(str).apply(lambda c: c.str.strip()) == "").all(axis=1)]
    if df.empty:
        raise ImportError_("The sheet is empty - no data rows were found.")
    return df.reset_index(drop=True)


def list_excel_sheets(file: Any) -> list[str]:
    """Return sheet names of an Excel upload."""
    try:
        return pd.ExcelFile(file).sheet_names
    except Exception as exc:
        raise ImportError_(f"Could not open the Excel file: {exc}") from exc


def read_upload(file: Any, sheet: str | int = 0) -> pd.DataFrame:
    """Read an uploaded .csv/.xlsx/.xls into an all-string DataFrame.

    keep_default_na=False keeps a header or value literally called "None".
    """
    name = getattr(file, "name", "").lower()
    try:
        file.seek(0)
        if name.endswith(".csv"):
            try:
                df = pd.read_csv(file, dtype=str, keep_default_na=False)
            except UnicodeDecodeError:
                file.seek(0)
                df = pd.read_csv(file, dtype=str, keep_default_na=False, encoding="latin-1")
        elif name.endswith((".xlsx", ".xls")):
            df = pd.read_excel(file, sheet_name=sheet, dtype=str, keep_default_na=False)
        else:
            raise ImportError_("Unsupported file type. Please upload .xlsx, .xls or .csv.")
    except ImportError_:
        raise
    except pd.errors.EmptyDataError as exc:
        raise ImportError_("The file is empty.") from exc
    except Exception as exc:
        raise ImportError_(f"Could not read the file ({exc}).") from exc
    return _finish(df)


def sheets_csv_url(url: str) -> str:
    """Convert a Google Sheets share link to a CSV export URL."""
    m = re.search(r"/spreadsheets/d/([a-zA-Z0-9_-]+)", url)
    if not m:
        raise ImportError_("That doesn't look like a Google Sheets URL.")
    gid = re.search(r"[#&?]gid=(\d+)", url)
    return f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv&gid={gid.group(1) if gid else 0}"


def read_google_sheet(url: str) -> pd.DataFrame:
    """Read a public ("Anyone with the link can view") Google Sheet."""
    export = sheets_csv_url(url)
    try:
        with urllib.request.urlopen(export, timeout=20) as resp:
            body = resp.read()
            ctype = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            raise ImportError_("Google denied access. Share the sheet as 'Anyone with the link can view' "
                               "and check the URL.") from exc
        raise ImportError_(f"Google returned HTTP {exc.code}.") from exc
    except Exception as exc:
        raise ImportError_(f"Could not reach Google Sheets: {exc}") from exc
    if "html" in ctype.lower():  # login page => private sheet
        raise ImportError_("The sheet appears to be private. Share it as 'Anyone with the link can view'.")
    try:
        df = pd.read_csv(io.BytesIO(body), dtype=str, keep_default_na=False)
    except Exception as exc:
        raise ImportError_(f"Could not parse the sheet as CSV: {exc}") from exc
    return _finish(df)


def read_google_sheet_api(url: str, service_account_json: dict[str, Any]) -> pd.DataFrame:
    """Advanced: read a private sheet via gspread + service account (share it with the account's email)."""
    try:
        import gspread
    except ImportError as exc:
        raise ImportError_("gspread is not installed. Run: pip install gspread") from exc
    try:
        gc = gspread.service_account_from_dict(service_account_json)
        sh = gc.open_by_url(url)
        gid = re.search(r"[#&?]gid=(\d+)", url)
        ws = sh.get_worksheet_by_id(int(gid.group(1))) if gid else sh.sheet1
        values = ws.get_all_values()
    except Exception as exc:
        raise ImportError_(f"Google API error: {exc}") from exc
    if len(values) < 2:
        raise ImportError_("The sheet is empty.")
    header = [h or f"Unnamed: {i}" for i, h in enumerate(values[0])]
    return _finish(pd.DataFrame(values[1:], columns=header, dtype=str))


# ---------- Mapping ----------
def is_row_number_column(header: str, series: pd.Series) -> bool:
    """True if a column looks like a row counter (1, 2, 3, ...)."""
    if _norm(header) in ROW_NUM_HEADERS or _norm(header).startswith("unnamed"):
        vals = series.astype(str).str.strip()
        vals = vals[vals != ""]
        return vals.empty or (vals.str.fullmatch(r"\d+").all())
    return False


def _status_fraction(series: pd.Series) -> float:
    vals = series.astype(str).str.strip()
    vals = vals[vals != ""]
    return 0.0 if vals.empty else float(vals.map(lambda v: normalize_status(v)[1] and _norm(v) in _STATUS_LOOKUP).mean())


def guess_mapping(df: pd.DataFrame) -> dict[str, str | None]:
    """Fuzzy-match headers to fields; fall back to content detection for status."""
    cols = [c for c in df.columns if not is_row_number_column(c, df[c])]
    mapping: dict[str, str | None] = {f: None for f in FIELDS}
    # A header literally called "None" (or blank) holding status-like values is the status column.
    for c in cols:
        if _norm(c) == "none" and _status_fraction(df[c]) >= 0.3:
            mapping["status"] = c
    scored = []
    for f, syns in SYNONYMS.items():
        for c in cols:
            n = _norm(c)
            s = 1.0 if n in syns else 0.9 if any(x in n.split() or x in n for x in syns) else \
                max(difflib.SequenceMatcher(None, n, x).ratio() for x in syns)
            if s >= 0.75:
                scored.append((s, f, c))
    used = {c for c in mapping.values() if c}
    for s, f, c in sorted(scored, reverse=True):
        if mapping[f] is None and c not in used:
            mapping[f] = c
            used.add(c)
    if mapping["status"] is None:
        best = max(((_status_fraction(df[c]), c) for c in cols if c not in used), default=(0, None))
        if best[0] >= 0.5:
            mapping["status"] = best[1]
    return mapping


# ---------- Cleaning ----------
@dataclass
class Prepared:
    """Result of cleaning: rows ready for insertion plus diagnostics."""
    rows: list[dict[str, Any]] = field(default_factory=list)
    invalid: int = 0
    blank: int = 0
    unknown_status: Counter = field(default_factory=Counter)


def _clean(v: Any) -> str:
    s = "" if v is None else str(v).strip()
    return "" if s.lower() == "nan" else s


def prepare_rows(df: pd.DataFrame, mapping: dict[str, str | None]) -> Prepared:
    """Trim, skip blanks/invalid rows, normalise statuses."""
    out = Prepared()
    for _, row in df.iterrows():
        rec = {f: _clean(row[c]) if c else "" for f, c in mapping.items()}
        if not any(_clean(v) for v in row.values):
            out.blank += 1
            continue
        if not rec["position"] or not rec["company"]:
            out.invalid += 1
            continue
        raw_status = rec["status"]
        rec["status"], known = normalize_status(raw_status)
        if not known:
            out.unknown_status[raw_status] += 1
        out.rows.append(rec)
    return out


# ---------- JobStreet "Activity > Applied" page ----------
JS_STATUS = {"applied on jobstreet": "Applied", "viewed by employer": "Viewed",
             "unlikely to progress": "Reject or Expired"}
_DATE = re.compile(r"^\d{1,2} [A-Za-z]{3} \d{4}")  # copied text appends a spoken-form date
_SALARY = re.compile(r"per (month|hour|year|week|day)\b|^(rm|s?\$|usd|myr)\s?\d", re.I)
_NOISE = {"show strong interest", "strong interest shown"}


def parse_jobstreet_activity(raw: str) -> list[dict[str, Any]]:
    """Parse text copied from JobStreet's Activity > Applied page.

    Accepts the bookmarklet's JSON ({text, links}) or plain text (Ctrl+A, Ctrl+C).
    Each card reads: [Expired] title, company, location, [salary], status line, date.
    Unrecognised status lines map to "None" and are kept in the notes.
    """
    text, links = raw, {}
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            text = obj.get("text", "")
            for link in obj.get("links", []):
                links.setdefault(link.get("t", ""), link.get("h", ""))
    except ValueError:
        pass
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    rows: list[dict[str, Any]] = []
    buf: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if i + 1 < len(lines) and _DATE.match(lines[i + 1]) and not _DATE.match(ln):
            hdr = buf[:]
            if hdr and _SALARY.search(hdr[-1]):
                hdr.pop()
            if len(hdr) >= 3:
                location, company, title = hdr.pop(), hdr.pop(), hdr.pop()
                # Copied text glues screen-reader labels onto values ("Job TitleIT Specialist").
                title = re.sub(r"^Job Title\s*", "", title)
                company = re.sub(r"^Advertiser\s*", "", company)
                location = re.sub(r"^Location\s*", "", location)
                expired = bool(hdr) and hdr[-1].lower() == "expired"
                try:
                    day = datetime.strptime(_DATE.match(lines[i + 1]).group(0), "%d %b %Y").date().isoformat()
                except ValueError:
                    day = None
                status = JS_STATUS.get(ln.lower(), "None")
                note = f"JobStreet: {ln}" + (" (job ad expired)" if expired else "")
                rows.append({"position": title, "company": company, "location": location, "status": status,
                             "notes": note, "job_url": links.get(title, ""), "date": day})
            buf, i = [], i + 2
            continue
        if ln.lower() not in _NOISE:
            buf.append(ln)
        i += 1
    return rows


# ---------- Hiredly "Job Activity > Application Status" page ----------
_HD_STATUS = [
    (re.compile(r"(application )?(viewed|under review|shortlisted)", re.I), "Viewed"),
    (re.compile(r"(application )?interview(ing)?", re.I), "Interview"),
    (re.compile(r"offered|hired|job offer", re.I), "Offer"),
    (re.compile(r"(application )?(unsuccessful|rejected)", re.I), "Reject or Expired"),
    (re.compile(r"(job )?(closed|expired)(\s*/\s*(closed|expired))?", re.I), "Reject or Expired"),
]
_HD_TYPE = re.compile(r"(full|part)[- ]?time|contract|internship|freelance|temporary|permanent", re.I)
_HD_NOISE = re.compile(r"posted\b.*|easily apply to similar jobs.*|view jobs", re.I)
_HD_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


_HD_LINK = re.compile(r"^\[(.+)\]\((https?://[^)\s]+/jobs/[^)\s]+)\)$")


def _hd_date(text: str) -> str | None:
    """Convert DD/MM/YYYY found in text to ISO, or None."""
    m = _HD_DATE.search(text)
    try:
        return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))).date().isoformat() if m else None
    except ValueError:
        return None


def _parse_hiredly_segments(lines: list[str], starts: list[int]) -> list[dict[str, Any]]:
    """Markdown copy: each card starts with a [Title](url) line; fields follow until the next card.

    Order inside a card: company, [status], location, category, job type, Applied on, posted..., footer.
    A card with no "Applied on" line (cut-off paste) still imports, dated today.
    """
    rows: list[dict[str, Any]] = []
    for n, st in enumerate(starts):
        m = _HD_LINK.match(lines[st])
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        seg = lines[st + 1:end]
        status_raw, jobtype, status, day, core = "", "", "Applied", None, []
        j = 0
        while j < len(seg):
            b = seg[j]
            j += 1
            if b.lower().startswith("applied on"):
                if not _HD_DATE.search(b) and j < len(seg) and _HD_DATE.fullmatch(seg[j]):
                    b, j = b + " " + seg[j], j + 1
                day = _hd_date(b)
                continue
            hit = next((st_ for pat, st_ in _HD_STATUS if pat.fullmatch(b)), None)
            if hit and not status_raw:
                status_raw, status = b, hit
            elif _HD_TYPE.fullmatch(b):
                jobtype = jobtype or b
            elif not _HD_NOISE.fullmatch(b):
                core.append(b)
        if len(core) < 2:
            continue
        category = core[2] if len(core) > 2 else ""
        note = " | ".join(x for x in [f"Hiredly: {status_raw or 'applied'}", category, jobtype] if x)
        rows.append({"position": m.group(1).strip(), "company": core[0], "location": core[1], "status": status,
                     "notes": note, "job_url": m.group(2), "date": day})
    return rows


def parse_hiredly_applications(raw: str) -> list[dict[str, Any]]:
    """Parse text copied from Hiredly's Application Status page.

    Every card ends with "Applied on: DD/MM/YYYY", so that line anchors the parse. In the lines before it,
    status and job-type lines are recognised by vocabulary; the last four remaining lines are
    title, company, location, category. No status line means plain "Applied".
    """
    text, links = raw, {}
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            text = obj.get("text", "")
            for link in obj.get("links", []):
                links.setdefault(link.get("t", ""), link.get("h", ""))
    except ValueError:
        pass
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    link_idx = [k for k, ln in enumerate(lines) if _HD_LINK.match(ln)]
    if link_idx:  # markdown-style copy with [Title](url) lines
        return _parse_hiredly_segments(lines, link_idx)
    rows: list[dict[str, Any]] = []
    buf: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.lower().startswith("applied on"):
            m = _HD_DATE.search(ln)
            if not m and i + 1 < len(lines):
                m = _HD_DATE.fullmatch(lines[i + 1])
                i += 1 if m else 0
            status_raw, jobtype, core = "", "", []
            for b in buf:
                hit = next((st for pat, st in _HD_STATUS if pat.fullmatch(b)), None)
                if hit:
                    status_raw, status = b, hit
                elif _HD_TYPE.fullmatch(b):
                    jobtype = b
                else:
                    core.append(b)
            if len(core) >= 3 and m:
                core = core[-4:]
                title, company, location = core[0], core[1], core[2]
                category = core[3] if len(core) == 4 else ""
                if not status_raw:
                    status = "Applied"
                day = datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))).date().isoformat()
                note = " | ".join(x for x in [f"Hiredly: {status_raw or 'applied'}", category, jobtype] if x)
                rows.append({"position": title, "company": company, "location": location, "status": status,
                             "notes": note, "job_url": links.get(title, ""), "date": day})
            buf = []
        elif not _HD_NOISE.fullmatch(ln):
            buf.append(ln)
        i += 1
    return rows


# ---------- MauKerja "Applied jobs" page ----------
_MK_JOB = re.compile(r"^\[(.+)\]\((https?://[^)\s]*maukerja\.my/[^)\s]*/job/[^)\s]+)\)$")
_MK_LINK = re.compile(r"^\[(.+)\]\(https?://[^)\s]+\)$")
_MK_STATUS = re.compile(r"(expired)?\s*(submitted|applied|viewed|shortlisted|interview(?:ing)?|offered|hired|"
                        r"rejected|unsuccessful)", re.I)
_MK_MAP = {"submitted": "Applied", "applied": "Applied", "viewed": "Viewed", "shortlisted": "Viewed",
           "interview": "Interview", "interviewing": "Interview", "offered": "Offer", "hired": "Offer",
           "rejected": "Reject or Expired", "unsuccessful": "Reject or Expired"}
_MK_MONEY = re.compile(r"^(myr|rm|sgd|usd|\$)\s?\d", re.I)
_T = r"(?:(?:full|part)[- ]?time|contract|internship|freelance|temporary|permanent)"
_MK_TYPE = re.compile(rf"{_T}(?:\s*,\s*{_T})*", re.I)


def parse_maukerja_applications(raw: str) -> list[dict[str, Any]]:
    """Parse text copied from MauKerja's applied-jobs page (markdown-style links).

    Each card starts with a [Title](.../job/...) line, then company (link or plain text), salary,
    job type, optional location, and a status line such as "Submitted" or "ExpiredSubmitted".
    The page shows no dates, so rows are dated today.
    """
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    starts = [k for k, ln in enumerate(lines) if _MK_JOB.match(ln)]
    if not starts:
        return _parse_maukerja_plain(lines)
    rows: list[dict[str, Any]] = []
    for n, st in enumerate(starts):
        m = _MK_JOB.match(lines[st])
        end = starts[n + 1] if n + 1 < len(starts) else len(lines)
        company = location = salary = jobtype = ""
        status, expired = "Applied", False
        for b in lines[st + 1:end]:
            sm = _MK_STATUS.fullmatch(b)
            if b.lower() == "expired":
                expired = True
            elif sm:  # status line closes the card; anything after it is page furniture
                status = _MK_MAP[sm.group(2).lower()]
                expired = expired or bool(sm.group(1))
                break
            elif _MK_MONEY.match(b):
                salary = b
            elif _MK_TYPE.fullmatch(b):
                jobtype = b
            elif not company:
                lm = _MK_LINK.match(b)
                company = lm.group(1).strip() if lm else b
            elif not location and len(b) > 1:
                location = b
        if not company:
            continue
        note = " | ".join(x for x in ["MauKerja: " + ("Submitted" if status == "Applied" else status)
                                       + (" (job ad expired)" if expired else ""), salary, jobtype] if x)
        rows.append({"position": m.group(1).strip(), "company": company, "location": location,
                     "status": status, "notes": note, "job_url": m.group(2), "date": None})
    return rows


_MK_SALARY_TEXT = re.compile(r".*(per month|per hour|per year|not disclosed|negotiable).*", re.I)


def _mk_note(status: str, expired: bool, salary: str, jobtype: str) -> str:
    return " | ".join(x for x in ["MauKerja: " + ("Submitted" if status == "Applied" else status)
                                   + (" (job ad expired)" if expired else ""), salary, jobtype] if x)


def _parse_maukerja_plain(lines: list[str]) -> list[dict[str, Any]]:
    """Plain-text copy (no links): each card is title, company, salary, job type, [location], status.

    The status line ("Submitted") closes a card. Title and company are the two lines right before the
    first salary/job-type line, so buttons or headings left over from the previous card are skipped.
    """
    rows: list[dict[str, Any]] = []
    buf: list[str] = []
    for ln in lines:
        sm = _MK_STATUS.fullmatch(ln)
        if not sm:
            buf.append(ln)
            continue
        expired = bool(sm.group(1)) or any(b.lower() == "expired" for b in buf)
        card = [b for b in buf if b.lower() != "expired"]
        buf = []
        is_meta = [bool(_MK_MONEY.match(b) or _MK_SALARY_TEXT.fullmatch(b) or _MK_TYPE.fullmatch(b)) for b in card]
        p = is_meta.index(True) if True in is_meta else None
        if p is not None and p >= 2:
            title, company = card[p - 2], card[p - 1]
            rest = card[p:]
            salary = next((b for b in rest if _MK_MONEY.match(b) or _MK_SALARY_TEXT.fullmatch(b)), "")
            jobtype = next((b for b in rest if _MK_TYPE.fullmatch(b)), "")
            location = next((b for b, meta in zip(rest, is_meta[p:]) if not meta), "")
        elif p is None and len(card) >= 2:
            tail = card[-3:] if len(card) >= 3 else card[-2:]
            title, company, location = tail[0], tail[1], tail[2] if len(tail) == 3 else ""
            salary = jobtype = ""
        else:
            continue
        status = _MK_MAP[sm.group(2).lower()]
        rows.append({"position": title, "company": company, "location": location, "status": status,
                     "notes": _mk_note(status, expired, salary, jobtype), "job_url": "", "date": None})
    return rows


# ---------- LinkedIn "My Jobs > Applied" page ----------
_LI_APPLIED = re.compile(r"^Applied\s+(\d+)\s*(mo|months?|yr|years?|y|w|weeks?|d|days?|h|hours?|m|min|minutes?)"
                         r"\s+ago$", re.I)
_LI_JOB = re.compile(r"^\[(.+)\]\((https?://[^)\s]*linkedin\.com/[^)\s]+)\)$")
_LI_STATUS = [
    (re.compile(r"application viewed|resume downloaded", re.I), "Viewed"),
    (re.compile(r".*interview.*", re.I), "Interview"),
    (re.compile(r"not selected|no longer (being considered|under consideration)|application (rejected|declined)|"
                r"not moving forward", re.I), "Reject or Expired"),
]
_LI_DAYS = {"mo": 30, "mon": 30, "yr": 365, "y": 365, "yea": 365, "w": 7, "wee": 7, "d": 1, "day": 1}


def _li_date(n: int, unit: str) -> str:
    """Turn LinkedIn's relative "3mo ago" into an approximate ISO date."""
    u = unit.lower()
    days = _LI_DAYS.get(u[:3], _LI_DAYS.get(u[:2], _LI_DAYS.get(u[:1], 0)))
    return (datetime.now() - timedelta(days=n * days)).date().isoformat()


def _li_title(t: str) -> tuple[str, str]:
    """Clean a title line; returns (title, url). Copied text doubles badged titles:
    "AI Engineer (Verified job)AI Engineer"."""
    m = _LI_JOB.match(t)
    url = m.group(2) if m else ""
    t = m.group(1) if m else t
    t = re.sub(r"\s*\((Verified job|Promoted)\)\s*", "", t).strip()
    half = len(t) // 2
    if len(t) % 2 == 0 and t[:half] == t[half:]:
        t = t[:half]
    return t.strip(), url


def parse_linkedin_applications(raw: str) -> list[dict[str, Any]]:
    """Parse text copied from LinkedIn's My Jobs > Applied page.

    Each card reads: title, "Company · Location (Workplace)", "Applied 3h ago", then optional lines such
    as "(Posted 3h ago)", "(No longer accepting applications)", "Application viewed". The "Applied" line
    anchors the parse; dates are approximate because LinkedIn only shows relative times.
    """
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    anchors = [k for k, ln in enumerate(lines) if _LI_APPLIED.match(ln)]
    rows: list[dict[str, Any]] = []
    for n, k in enumerate(anchors):
        # Company line holds " · "; look a few lines back in case of extra badges in between.
        ci = next((j for j in range(k - 1, max(k - 4, 0), -1) if "·" in lines[j]), None)
        if ci is None or ci < 1:
            continue
        title, url = _li_title(lines[ci - 1])
        company, _, location = (p.strip() for p in lines[ci].partition("·"))
        workplace = ""
        wm = re.search(r"\s*\((On-site|Remote|Hybrid)\)$", location, re.I)
        if wm:
            workplace, location = wm.group(1), location[:wm.start()].strip()
        am = _LI_APPLIED.match(lines[k])
        day = _li_date(int(am.group(1)), am.group(2))
        end = anchors[n + 1] - 2 if n + 1 < len(anchors) else len(lines)
        status, status_raw, closed = "Applied", "", False
        for b in lines[k + 1:end]:
            if re.fullmatch(r"\(?no longer accepting applications\)?", b, re.I):
                closed = True
                continue
            hit = next((st for pat, st in _LI_STATUS if pat.fullmatch(b)), None)
            if hit and not status_raw:
                status, status_raw = hit, b
        if not title or not company:
            continue
        note = " | ".join(x for x in ["LinkedIn: " + (status_raw or "applied")
                                       + (" (no longer accepting applications)" if closed else ""), workplace] if x)
        rows.append({"position": title, "company": company, "location": location, "status": status,
                     "notes": note, "job_url": url, "date": day})
    return rows


def parse_activity(raw: str) -> tuple[str, list[dict[str, Any]]]:
    """Detect the source site from the copied text and parse it. Returns (site, rows)."""
    if "maukerja.my/" in raw:
        return "MauKerja", parse_maukerja_applications(raw)
    if "linkedin.com/" in raw or re.search(r"^\s*Applied\s+\d+\s*[a-z]+\s+ago\s*$", raw, re.I | re.M):
        return "LinkedIn", parse_linkedin_applications(raw)
    if re.search(r"applied on:?\s*\d{1,2}/\d{1,2}/\d{4}", raw, re.I) or "Application Status" in raw \
            or "hiredly.com/" in raw:
        return "Hiredly", parse_hiredly_applications(raw)
    if re.search(r"^\s*(Expired\s*)?Submitted\s*$", raw, re.I | re.M):  # MauKerja plain-text copy
        return "MauKerja", parse_maukerja_applications(raw)
    return "JobStreet", parse_jobstreet_activity(raw)