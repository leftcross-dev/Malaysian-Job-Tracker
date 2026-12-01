"""Streamlit UI for the job application tracker. Run: streamlit run app.py"""
from __future__ import annotations

import io
import json
import sqlite3
from datetime import date, timedelta

import pandas as pd
import streamlit as st

import db
import importer

try:
    import plotly.express as px
    import plotly.graph_objects as go
except ImportError:  # optional: dashboard falls back to a plain bar chart
    px = go = None

STALE_DAYS = 14
COLORS = {"Applied": "#bfdbfe", "Viewed": "#fef08a", "Interview": "#fdba74", "Offer": "#86efac",
          "Reject or Expired": "#991b1b"}

st.set_page_config(page_title="Job Tracker", page_icon="📋", layout="wide")
db.init_db()


def row_style(row: pd.Series) -> list[str]:
    """CSS for a whole row, coloured by its status (no colour for None)."""
    bg = COLORS.get(row["status"])
    if not bg:
        return [""] * len(row)
    fg = "white" if row["status"] == "Reject or Expired" else "black"
    return [f"background-color: {bg}; color: {fg}"] * len(row)


def styled(df: pd.DataFrame):
    """Colour every row by its status."""
    return df.style.apply(row_style, axis=1)


def add_stale(df: pd.DataFrame) -> pd.DataFrame:
    """Add a Stale flag: untouched 14+ days and still open."""
    cutoff = (date.today() - timedelta(days=STALE_DAYS)).isoformat()
    df = df.copy()
    df["stale"] = (df["date_updated"] < cutoff) & ~df["status"].isin(["Offer", "Reject or Expired"])
    return df


# ------------------------------------------------------------------ data
all_df = add_stale(db.fetch_all())

# ------------------------------------------------------------------ dashboard
st.markdown("""<style>
.block-container {padding-top: 1.5rem; max-width: 1400px;}
div[data-testid="stVerticalBlockBorderWrapper"] {border-radius: 12px;}
.kpi-label {font-size: .82rem; opacity: .7; margin-bottom: 2px;}
.kpi-value {font-size: 2rem; font-weight: 700; line-height: 1.15;}
.kpi-delta {font-size: .75rem; padding: 2px 8px; border-radius: 6px; display: inline-block; margin-top: 4px;}
.up {background: rgba(34,197,94,.16); color: #4ade80;}
.down {background: rgba(239,68,68,.16); color: #f87171;}
.flat {background: rgba(148,163,184,.16); color: #cbd5e1;}
</style>""", unsafe_allow_html=True)

CHART = {**COLORS, "Reject or Expired": "#ef4444", "None": "#6b7280"}  # brighter reds/greys for dark charts
RANGES = {"1M": 30, "3M": 90, "6M": 180, "All": None}
STAGES = ["Applied", "Viewed", "Interview", "Offer", "Reject or Expired"]


def style_fig(fig, height: int):
    """Transparent, minimal Plotly styling that blends into the dark cards."""
    fig.update_layout(height=height, margin=dict(l=0, r=0, t=8, b=0), paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", legend=dict(orientation="h", y=-0.15, title=None))
    fig.update_xaxes(showgrid=False, title=None)
    fig.update_yaxes(gridcolor="rgba(148,163,184,.15)", title=None)
    return fig


def spark(values: pd.Series, bars: bool):
    """Tiny axis-less chart for a KPI card (None without plotly)."""
    if go is None or values.empty:
        return None
    trace = (go.Bar(x=values.index, y=values.values, marker_color="#818cf8") if bars else
             go.Scatter(x=values.index, y=values.values, mode="lines", line=dict(color="#4ade80", width=2),
                        fill="tozeroy", fillcolor="rgba(74,222,128,.15)"))
    fig = go.Figure(trace)
    fig.update_layout(height=60, margin=dict(l=0, r=0, t=0, b=0), paper_bgcolor="rgba(0,0,0,0)",
                      plot_bgcolor="rgba(0,0,0,0)", xaxis=dict(visible=False), yaxis=dict(visible=False),
                      showlegend=False)
    return fig


def kpi(col, label: str, value: str, delta: str, tone: str, fig=None) -> None:
    """One KPI card: label, big number, coloured delta pill, optional sparkline."""
    with col.container(border=True, height=185):
        st.markdown(f'<div class="kpi-label">{label}</div><div class="kpi-value">{value}</div>'
                    f'<span class="kpi-delta {tone}">{delta}</span>', unsafe_allow_html=True)
        if fig is not None:
            st.plotly_chart(fig, width="stretch", config={"displayModeBar": False}, key=f"spark_{label}")


def card(col, title: str, subtitle: str):
    """Bordered chart card with a title and caption; returns the container."""
    box = col.container(border=True)
    box.markdown(f"**{title}**")
    box.caption(subtitle)
    return box


def render_dashboard(df: pd.DataFrame) -> None:
    """KPI cards, trend/pipeline charts, status donut and a 'needs attention' list."""
    counts = df["status"].value_counts().reindex(db.STATUSES, fill_value=0)
    added = pd.to_datetime(df["date_added"])
    today = pd.Timestamp(date.today())
    last30 = int((added > today - pd.Timedelta(days=30)).sum())
    prev30 = int(((added > today - pd.Timedelta(days=60)) & (added <= today - pd.Timedelta(days=30))).sum())
    weekly = df.assign(d=added).set_index("d").resample("W").size()
    base = counts[STAGES].sum()
    rate = (counts["Interview"] + counts["Offer"]) / base * 100 if base else 0.0
    stale = df[df["stale"]]

    k = st.columns(4)
    kpi(k[0], "Total applications", str(len(df)), f"{last30} in last 30 days ({last30 - prev30:+d} vs prior)",
        "up" if last30 > prev30 else "down" if last30 < prev30 else "flat", spark(weekly.cumsum(), False))
    kpi(k[1], "Avg per week (last 4)", f"{weekly.tail(4).mean():.1f}", f"{int(weekly.iloc[-1])} this week",
        "flat", spark(weekly, True))
    kpi(k[2], "Interview rate", f"{rate:.0f}%", f"{int(counts['Interview'] + counts['Offer'])} interview/offer",
        "up" if rate else "flat")
    kpi(k[3], "Needs attention", str(len(stale)), f"no update in {STALE_DAYS}+ days",
        "down" if len(stale) else "up")

    if px is None:
        st.bar_chart(counts)
        return
    left, right = st.columns([2, 1])
    box = card(left, "Applications over time", "New applications per week, coloured by current status")
    wk = df.assign(week=added.dt.to_period("W").dt.start_time).groupby(["week", "status"]).size().reset_index(name="n")
    box.plotly_chart(style_fig(px.bar(wk, x="week", y="n", color="status", color_discrete_map=CHART,
                                      category_orders={"status": db.STATUSES}), 300), width="stretch")
    box = card(right, "Pipeline", "Where your applications stand")
    fdf = pd.DataFrame({"status": STAGES, "n": counts[STAGES].values})
    fig = px.bar(fdf, x="n", y="status", orientation="h", color="status", text="n", color_discrete_map=CHART)
    fig.update_yaxes(autorange="reversed")
    fig.update_layout(showlegend=False)
    box.plotly_chart(style_fig(fig, 300), width="stretch")

    left, right = st.columns([1, 2])
    box = card(left, "By status", "Share of all applications")
    nz = counts[counts > 0]
    fig = px.pie(names=nz.index, values=nz.values, hole=0.68, color=nz.index, color_discrete_map=CHART)
    fig.update_traces(textinfo="none", sort=False)
    fig.add_annotation(text=f"<b>{len(df)}</b><br>total", showarrow=False, font=dict(size=22))
    box.plotly_chart(style_fig(fig, 300), width="stretch")
    box = card(right, "Needs attention", f"Open applications untouched for {STALE_DAYS}+ days, oldest first")
    if stale.empty:
        box.success("Nothing stale. Nice work.")
    else:
        idle = (today - pd.to_datetime(stale["date_updated"])).dt.days
        table = stale.assign(days_idle=idle).sort_values("days_idle", ascending=False)
        box.dataframe(table[["position", "company", "status", "days_idle"]].head(10), hide_index=True,
                      width="stretch", height=260)


head, ctl = st.columns([3, 2], vertical_alignment="center")
head.markdown("## 📋 Job Application Tracker")
choice = ctl.segmented_control("Range", list(RANGES), default="All", label_visibility="collapsed") or "All"
days = RANGES[choice]
dash_df = all_df if days is None else all_df[pd.to_datetime(all_df["date_added"]) >
                                              pd.Timestamp(date.today()) - pd.Timedelta(days=days)]
head.caption(f"All sources · {'all time' if days is None else 'last ' + choice} · {len(dash_df)} applications")
if dash_df.empty:
    st.info("No applications in this range yet. Add one, or use the Sync / Import tabs below.")
else:
    render_dashboard(dash_df)

# ------------------------------------------------------------------ sidebar filters
with st.sidebar:
    st.header("Filters")
    f_status = st.multiselect("Status", db.STATUSES)
    f_company = st.multiselect("Company", sorted(all_df["company"].dropna().unique()))
    f_loc = st.multiselect("Location", sorted(all_df["location"].dropna().unique()))
    f_text = st.text_input("Search")
    f_stale = st.checkbox(f"Only stale (>{STALE_DAYS} days)")

view = all_df
if f_status:
    view = view[view["status"].isin(f_status)]
if f_company:
    view = view[view["company"].isin(f_company)]
if f_loc:
    view = view[view["location"].isin(f_loc)]
if f_text:
    mask = view[["position", "company", "location", "notes"]].fillna("").apply(
        lambda c: c.str.contains(f_text, case=False, regex=False)).any(axis=1)
    view = view[mask]
if f_stale:
    view = view[view["stale"]]

# ------------------------------------------------------------------ table
tab_edit, tab_js, tab_color, tab_add, tab_import, tab_export = st.tabs(
    ["✏️ Edit", "🔄 Sync", "🎨 Colour view", "➕ Add", "📥 Import file/Sheet", "📤 Export"])

with tab_edit:
    gen = st.session_state.setdefault("edit_gen", 0)
    key = f"editor_{hash(tuple(view['id']))}_{gen}"  # new key when rows change, so edits never hit the wrong row
    st.caption(f"{len(view)} of {len(all_df)} applications. Edit cells, tick the delete column to remove rows, "
               "then click Save.")
    editor_df = view.assign(delete=False)[["id", "position", "company", "location", "status", "notes",
                                           "job_url", "date_added", "date_updated", "stale", "delete"]]
    edited = st.data_editor(
        styled(editor_df), hide_index=True, width="stretch", num_rows="fixed", key=key,
        disabled=["id", "date_added", "date_updated", "stale"],
        column_config={
            "status": st.column_config.SelectboxColumn("status", options=db.STATUSES, required=True),
            "job_url": st.column_config.LinkColumn("job_url"),
            "stale": st.column_config.CheckboxColumn("stale"),
            "delete": st.column_config.CheckboxColumn("delete"),
        },
    )
    if st.button("Save changes", type="primary"):
        orig = editor_df.set_index("id")
        errors, changed = [], 0
        to_delete = edited.loc[edited["delete"], "id"].astype(int).tolist()
        for _, row in edited[~edited["delete"]].iterrows():
            o = orig.loc[row["id"]]
            diff = {c: (row[c] if pd.notna(row[c]) else None) for c in db.EDITABLE
                    if (row[c] if pd.notna(row[c]) else None) != (o[c] if pd.notna(o[c]) else None)}
            if not diff:
                continue
            if ("position" in diff and not str(diff["position"] or "").strip()) or \
               ("company" in diff and not str(diff["company"] or "").strip()):
                errors.append(f"Row {row['id']}: position and company are required.")
                continue
            try:
                db.update_application(int(row["id"]), diff)
                changed += 1
            except sqlite3.IntegrityError:
                errors.append(f"Row {row['id']}: would duplicate an existing position + company.")
        deleted = db.delete_applications(to_delete)
        for e in errors:
            st.error(e)
        if not errors:
            st.session_state["edit_gen"] = gen + 1
            st.toast(f"Saved {changed} change(s), deleted {deleted}.")
            st.rerun()

    with st.expander("Danger zone"):
        st.write(f"Delete all {len(all_df)} records, regardless of the current filters. This cannot be undone. "
                 "Export a backup first if you may need the data.")
        phrase = st.text_input("Type DELETE ALL to confirm", key=f"del_all_{gen}")
        if st.button("Delete all records", disabled=not len(all_df) or phrase.strip() != "DELETE ALL"):
            removed = db.delete_all()
            st.session_state["edit_gen"] = gen + 1
            st.toast(f"Deleted all {removed} records.")
            st.rerun()

with tab_color:
    st.dataframe(styled(view.drop(columns=["id"])), width="stretch", hide_index=True)

with tab_add:
    with st.form("add", clear_on_submit=True):
        c1, c2 = st.columns(2)
        pos, comp = c1.text_input("Position *"), c2.text_input("Company *")
        loc, url = c1.text_input("Location"), c2.text_input("Job URL")
        status = c1.selectbox("Status", db.STATUSES)
        notes = c2.text_area("Notes")
        if st.form_submit_button("Add application"):
            if not pos.strip() or not comp.strip():
                st.error("Position and company are required.")
            elif db.add_application(pos, comp, loc, status, notes, url):
                st.success("Added.")
                st.rerun()
            else:
                st.warning("That position + company already exists.")

# ------------------------------------------------------------------ import
with tab_import:
    src = st.radio("Source", ["Upload file", "Google Sheets URL", "Google Sheets API (advanced)"], horizontal=True)
    try:
        if src == "Upload file":
            up = st.file_uploader("Excel or CSV", type=["xlsx", "xls", "csv"])
            sheet: str | int = 0
            if up and up.name.lower().endswith((".xlsx", ".xls")):
                names = importer.list_excel_sheets(up)
                sheet = st.selectbox("Sheet", names) if len(names) > 1 else names[0]
            if up and st.button("Load file"):
                st.session_state["imp_df"] = importer.read_upload(up, sheet)
        elif src == "Google Sheets URL":
            st.info("The sheet must be shared as **Anyone with the link can view**. "
                    "The tab is chosen by the `gid=` in the URL.")
            url = st.text_input("Google Sheets URL")
            if url and st.button("Load sheet"):
                st.session_state["imp_df"] = importer.read_google_sheet(url)
        else:
            st.info("Needs `pip install gspread`. Create a service account, share the sheet with its email, "
                    "and paste/upload the JSON key. Works with private sheets.")
            url = st.text_input("Google Sheets URL", key="api_url")
            key_file = st.file_uploader("Service account JSON", type=["json"])
            if url and key_file and st.button("Load via API"):
                st.session_state["imp_df"] = importer.read_google_sheet_api(url, json.load(key_file))
    except importer.ImportError_ as exc:
        st.error(str(exc))
    except json.JSONDecodeError:
        st.error("That is not a valid service account JSON file.")

    df = st.session_state.get("imp_df")
    if df is not None:
        st.subheader("Column mapping")
        guess = importer.guess_mapping(df)
        opts = ["(none)"] + list(df.columns)
        mapping: dict[str, str | None] = {}
        mcols = st.columns(len(importer.FIELDS))
        for mc, f in zip(mcols, importer.FIELDS):
            default = opts.index(guess[f]) if guess[f] in opts else 0
            label = f + (" *" if f in importer.REQUIRED else "")
            pick = mc.selectbox(label, opts, index=default, key=f"map_{f}")
            mapping[f] = None if pick == "(none)" else pick
        st.caption("Row-number columns are ignored automatically. If your status header is wrong "
                   "(e.g. literally 'None'), just pick the right column under *status*.")
        chosen = [c for c in mapping.values() if c]
        if len(chosen) != len(set(chosen)):
            st.warning("The same column is mapped to more than one field.")
        st.write("Preview (first 10 rows, as they will be imported):")
        prev = importer.prepare_rows(df.head(10), mapping)
        st.dataframe(pd.DataFrame(prev.rows), width="stretch", hide_index=True)

        if st.button("Import all rows", type="primary"):
            if not (mapping["position"] and mapping["company"]):
                st.error("Map both position and company before importing.")
            else:
                prep = importer.prepare_rows(df, mapping)
                inserted, dupes = db.bulk_insert(prep.rows)
                st.success(f"✅ {inserted} imported · {dupes} duplicates skipped · {prep.invalid} invalid rows "
                           f"(missing position/company) · {prep.blank} blank rows ignored")
                if prep.unknown_status:
                    st.warning("Unknown statuses mapped to 'None': " +
                               ", ".join(f"'{k}' ×{v}" for k, v in prep.unknown_status.items()))
                del st.session_state["imp_df"]
                st.button("Refresh table")

# ------------------------------------------------------------------ auto-sync
with tab_js:
    st.markdown("**Sync from JobStreet, Hiredly or MauKerja in 3 steps**\n\n"
                "1. Open your applications page (JobStreet: *Activity → Applied*, Hiredly: *Job Activity → "
                "Application Status*, MauKerja: your applied jobs list).\n"
                "2. Press **Ctrl+A**, then **Ctrl+C** (Mac: Cmd+A, Cmd+C).\n"
                "3. Paste below and click **Import / update**. Repeat for page 2 or other tabs.")
    raw = st.text_area("Paste copied page here", height=140, key="js_raw")
    if raw.strip():
        site, parsed = importer.parse_activity(raw)
        if not parsed:
            st.error("No applications recognised. Copy the whole applications list page (Ctrl+A, Ctrl+C) "
                     "while it is showing your applied jobs.")
        else:
            st.write(f"{len(parsed)} {site} applications found:")
            st.dataframe(pd.DataFrame(parsed).drop(columns=["notes", "job_url"]), width="stretch", hide_index=True)
            st.caption("New jobs are added. Existing ones update status only if still None/Viewed/Applied, "
                       "so your own Interview/Offer/Reject statuses are never overwritten.")
            if st.button("Import / update", type="primary"):
                n_new, n_upd, n_same = db.upsert_captured(parsed)
                st.success(f"{n_new} new · {n_upd} status updated · {n_same} unchanged. Open the Edit tab to see them.")

# ------------------------------------------------------------------ export
with tab_export:
    export_df = all_df[["position", "company", "location", "status", "date_added", "date_updated",
                        "notes", "job_url"]]
    st.download_button("⬇️ CSV", export_df.to_csv(index=False).encode("utf-8"),
                       "applications.csv", "text/csv")
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        export_df.to_excel(w, index=False, sheet_name="Applications")
    st.download_button("⬇️ Excel (.xlsx)", buf.getvalue(), "applications.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")