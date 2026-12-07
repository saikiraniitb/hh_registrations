import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
from bson import ObjectId
from pymongo import MongoClient
from streamlit_autorefresh import st_autorefresh

st.set_page_config(page_title="Hiringhood | Multi-contest MCQ Monitor", page_icon="📊", layout="wide")
IST = ZoneInfo("Asia/Kolkata")


def setting(name, default):
    value = os.getenv(name)
    if value is not None:
        return value
    try:
        return st.secrets.get(name, default)
    except Exception:
        return default


DB_NAME = setting("MONGO_DB", "Marketplace")
DEFAULT_IDS = [
    "6ae0de9ac4a2c5c791cfea9f",  # Data Engineer - Mid
    "6ae0de2aadbc2668e8190525",  # Data Engineer - Junior
    "6ae0dfbfadbc2668e8190529",  # Data Engineer - Senior
]
CONTEST_IDS = [x.strip() for x in setting("MATCHDAY_CONTEST_IDS", ",".join(DEFAULT_IDS)).split(",") if x.strip()]
REFRESH_MS = max(1, int(setting("REFRESH_MINUTES", "25"))) * 60 * 1000


def sid(value):
    return str(value) if value is not None else ""


def mongo_ids(values):
    result = list(values)
    for value in values:
        if isinstance(value, str) and ObjectId.is_valid(value):
            result.append(ObjectId(value))
    return result


def timestamp(value):
    if not isinstance(value, datetime):
        return datetime.min.replace(tzinfo=timezone.utc)
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def fmt_date(value):
    return timestamp(value).astimezone(IST).strftime("%d %b %Y %I:%M %p") if isinstance(value, datetime) else ""


def date_label(value):
    """Normalize Mongo booking dates (date, datetime, or string) for selection and grouping."""
    if isinstance(value, datetime):
        return timestamp(value).astimezone(IST).strftime("%Y-%m-%d")
    if value is None or str(value).strip() == "":
        return ""
    text = str(value).strip()
    if len(text) == 10 and text[4] == "-":
        try:
            return datetime.strptime(text, "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            pass
    parsed = pd.to_datetime(text, errors="coerce", dayfirst=True)
    return parsed.strftime("%Y-%m-%d") if not pd.isna(parsed) else str(value).strip()


def normal_email(value):
    return str(value or "").strip().casefold()


def jobseeker_location(profile):
    """Prefer current employment location; use resume address when unavailable."""
    work = profile.get("work_experience") or []
    records = work if isinstance(work, list) else [work]
    current = next((w for w in records if isinstance(w, dict) and w.get("isCurrentlyWorking") and w.get("currentLocation")), None)
    if current:
        return str(current["currentLocation"]).strip()
    resume = ((profile.get("completeResumeDetails") or {}).get("parsed_resume") or {}).get("ResumeParserData") or {}
    addresses = resume.get("Address") or []
    if isinstance(addresses, dict):
        addresses = [addresses]
    for address in addresses:
        if not isinstance(address, dict):
            continue
        city = str(address.get("City") or "").strip()
        state = str(address.get("State") or "").strip()
        if city:
            return ", ".join(x for x in (city, state) if x and x.casefold() != city.casefold())
    return next((str(w.get("currentLocation")).strip() for w in records if isinstance(w, dict) and w.get("currentLocation")), "")


def name_from(profile, user):
    info = profile.get("personal_info") or {}
    return " ".join(str(info.get(k) or "").strip() for k in ("firstName", "middleName", "lastName")).strip() or " ".join(str(user.get(k) or "").strip() for k in ("firstName", "lastName")).strip() or user.get("name") or ""


@st.cache_resource
def get_client(uri):
    return MongoClient(uri, serverSelectionTimeoutMS=12000, readPreference="secondaryPreferred")


@st.cache_data(ttl=60, show_spinner="Reading MongoDB…")
def load_data(_client, ids):
    db = _client[DB_NAME]
    cid_values = mongo_ids(list(ids))
    contests = list(db.contests.find({"contestId": {"$in": cid_values}}, {"contestId": 1, "details.jobDetails.jobTitle": 1}))
    titles = {sid(c.get("contestId")): (c.get("details") or {}).get("jobDetails", {}).get("jobTitle", sid(c.get("contestId"))) for c in contests}
    members = list(db.jobSeekerContests.find({"contestId": {"$in": cid_values}}, {"contestId": 1, "jobSeekerId": 1, "applicationStatus": 1, "byRecruiter": 1, "referedBy": 1, "createdAt": 1}))
    attempts = list(db.mcqAttempts.find({"contestId": {"$in": cid_values}}, {"contestId": 1, "jobseekerId": 1, "recruiterId": 1, "status": 1, "startedAt": 1, "submittedAt": 1, "result.percentageScore": 1}))
    candidate_ids = {sid(x.get("jobSeekerId")) for x in members if x.get("jobSeekerId")}
    candidate_ids.update(sid(x.get("jobseekerId")) for x in attempts if x.get("jobseekerId"))
    uploads = list(db.recruiterAddProfiles.find({"contestId": {"$in": cid_values}}, {"contestId": 1, "recruiterId": 1, "jobseekerDetails.jsId": 1, "jobseekerDetails.source": 1, "jobseekerDetails.createdAt": 1, "jobseekerDetails.phygitalData": 1}))
    candidate_ids.update(sid(item.get("jsId")) for u in uploads for item in (u.get("jobseekerDetails") or []) if item.get("jsId"))
    users = list(db.users.find({"_id": {"$in": mongo_ids(list(candidate_ids))}}, {"email": 1, "source": 1, "name": 1, "firstName": 1, "lastName": 1, "createdAt": 1}))
    profiles = list(db.jobSeekerProfile.find({"_id": {"$in": mongo_ids(list(candidate_ids))}}, {"personal_info.firstName": 1, "personal_info.middleName": 1, "personal_info.lastName": 1, "personal_info.email": 1, "personal_info.phoneNumber": 1, "work_experience.currentLocation": 1, "work_experience.isCurrentlyWorking": 1, "completeResumeDetails.parsed_resume.ResumeParserData.Address.City": 1, "completeResumeDetails.parsed_resume.ResumeParserData.Address.State": 1}))
    # One upload may appear multiple times. Choose a candidate/contest-specific record without multiplying totals.
    recruiter_ids = {sid(a.get("recruiterId")) for a in attempts if a.get("recruiterId")}
    recruiter_ids.update(sid(u.get("recruiterId")) for u in uploads if u.get("recruiterId"))
    recruiters = list(db.recruiterProfile.find({"_id": {"$in": mongo_ids(list(recruiter_ids))}}, {"basic_details.firstName": 1, "basic_details.middleName": 1, "basic_details.lastName": 1, "additionalData.display_name": 1}))
    recruiter_users = list(db.users.find({"_id": {"$in": mongo_ids(list(recruiter_ids))}}, {"email": 1, "role": 1}))
    return titles, members, attempts, users, profiles, uploads, recruiters, recruiter_users


def build_rows(data):
    titles, members, attempts, users, profiles, uploads, recruiters, recruiter_users = data
    user_map = {sid(u["_id"]): u for u in users}
    profile_map = {sid(p["_id"]): p for p in profiles}
    recruiter_map = {sid(r["_id"]): r for r in recruiters}
    recruiter_user_map = {sid(u["_id"]): u for u in recruiter_users}
    # Preserve contest-specific membership, even if the same candidate joins several contests.
    membership = {}
    for m in members:
        k = (sid(m.get("contestId")), sid(m.get("jobSeekerId")))
        if k[0] and k[1] and (k not in membership or timestamp(m.get("createdAt")) > timestamp(membership[k].get("createdAt"))):
            membership[k] = m
    latest = {}
    for a in attempts:
        k = (sid(a.get("contestId")), sid(a.get("jobseekerId")))
        if not k[0] or not k[1]:
            continue
        old = latest.get(k)
        if not old or timestamp(a.get("submittedAt") or a.get("startedAt")) >= timestamp(old.get("submittedAt") or old.get("startedAt")):
            latest[k] = a
    sources = {}
    upload_dates = {}
    for upload in uploads:
        cid = sid(upload.get("contestId"))
        for item in upload.get("jobseekerDetails", []):
            k = (cid, sid(item.get("jsId")))
            if not k[0] or not k[1]:
                continue
            day = date_label(item.get("createdAt"))
            if day:
                upload_dates.setdefault(k, set()).add(day)
            if k not in sources or timestamp(item.get("createdAt")) >= timestamp(sources[k][0].get("createdAt")):
                sources[k] = (item, sid(upload.get("recruiterId")))
    # Phygital slot bookings are nested in recruiterAddProfiles for each contest/jobseeker.
    # Read every upload record: the latest profile upload need not be the record holding a booking.
    booking_map = {}
    for upload in uploads:
        cid = sid(upload.get("contestId"))
        for item in upload.get("jobseekerDetails") or []:
            jid = sid(item.get("jsId"))
            if not cid or not jid:
                continue
            for booking in item.get("phygitalData") or []:
                if not isinstance(booking, dict) or not booking.get("slotDate") or not booking.get("slotTime"):
                    continue
                key = (cid, jid)
                previous = booking_map.get(key)
                if previous is None or timestamp(booking.get("bookedAt")) >= timestamp(previous.get("bookedAt")):
                    booking_map[key] = booking
    rows = []
    for cid, jid in sorted(set(membership) | set(latest) | set(sources)):
        m = membership.get((cid, jid), {})
        a = latest.get((cid, jid), {})
        u = user_map.get(jid, {})
        p = profile_map.get(jid, {})
        info = p.get("personal_info") or {}
        upload, upload_rid = sources.get((cid, jid), ({}, ""))
        rid = upload_rid or sid(a.get("recruiterId"))
        r = recruiter_map.get(rid, {})
        details = r.get("basic_details") or {}
        recruiter_name = " ".join(str(details.get(k) or "").strip() for k in ("firstName", "middleName", "lastName")).strip() or (r.get("additionalData") or {}).get("display_name") or ""
        rec_email = recruiter_user_map.get(rid, {}).get("email") or details.get("email") or ""
        if not recruiter_name and rec_email:
            recruiter_name = rec_email.split("@")[0].replace(".", " ").title()
        completed = a.get("status") == "evaluated" and bool(a.get("submittedAt"))
        has_attempt = bool(a)
        booking = booking_map.get((cid, jid))
        if completed and booking:
            state = "🟢 MCQ + slot booked"
        elif completed:
            state = "🟠 MCQ completed only"
        elif booking:
            state = "🔵 Slot booked, MCQ pending"
        elif a.get("status") == "in_progress":
            state = "🟡 MCQ in progress"
        else:
            state = "⚪ Not completed"
        rows.append({
            "Contest": titles.get(cid, cid), "Contest ID": cid,
            "Name": name_from(p, u),
            "Email": u.get("email") or info.get("email") or "",
            "Phone Number": info.get("phoneNumber") or "",
            "Jobseeker Location": jobseeker_location(p),
            "Profile Source": upload.get("source") or u.get("source") or "",
            "Platform Upload Date": date_label(upload.get("createdAt")),
            "_Upload Dates": tuple(sorted(upload_dates.get((cid, jid), set()))),
            "Recruiter Name": recruiter_name,
            "Recruiter Email": rec_email,
            "MCQ Given?": "Yes" if has_attempt else "No",
            "MCQ Given For": titles.get(cid, cid) if has_attempt else "",
            "Status": state, "MCQ Status": a.get("status") or "Not started",
            "Score (%)": (a.get("result") or {}).get("percentageScore"),
            "MCQ Started (IST)": fmt_date(a.get("startedAt")),
            "Submitted (IST)": fmt_date(a.get("submittedAt")),
            "MCQ Completed Date": date_label(a.get("submittedAt")) if completed else "",
            "Application Status": m.get("applicationStatus") or "",
            "Slot Date": booking.get("slotDate", "") if booking else "",
            "Slot Time": booking.get("slotTime", "") if booking else "",
            "Jobseeker ID": jid,
        })
    return pd.DataFrame(rows)


st.title("Hiringhood · Multi-contest MCQ Monitor")
st.caption("Data Engineer Junior / Mid / Senior · 25-minute auto-refresh while open · read-only")
uri = os.getenv("MONGODB_URI", "")
if not uri:
    try:
        uri = st.secrets.get("MONGODB_URI", "")
    except Exception:
        uri = ""
if not uri:
    st.error("Configure MONGODB_URI as a Streamlit secret or environment variable using a read-only MongoDB user.")
    st.stop()
if "<username>" in uri or "<cluster>" in uri or "<url-encoded-password>" in uri:
    st.error("Replace the sample MONGODB_URI in .streamlit/secrets.toml with your MongoDB connection string, then refresh this page.")
    st.stop()
if not CONTEST_IDS or any(not ObjectId.is_valid(cid) for cid in CONTEST_IDS):
    st.error("MATCHDAY_CONTEST_IDS must be a comma-separated list of valid MongoDB ObjectIds.")
    st.stop()

st_autorefresh(interval=REFRESH_MS, limit=None, key="multi_contest_refresh")
if st.button("↻ Refresh now"):
    st.cache_data.clear()
    st.rerun()

try:
    data = load_data(get_client(uri), tuple(CONTEST_IDS))
    df = build_rows(data)
except Exception as exc:
    st.error("Could not retrieve MongoDB data. Check access, network and collection permissions.")
    st.caption(type(exc).__name__)
    st.stop()

if df.empty:
    st.warning("No contest memberships or MCQ attempts found for the configured contest IDs.")
    st.stop()

all_names = [data[0].get(cid, cid) for cid in CONTEST_IDS]
selected = st.multiselect("Contests", options=all_names, default=all_names)
view = df[df["Contest"].isin(selected)]
st.caption(f"Last fetched {datetime.now(IST).strftime('%d %b %Y %I:%M:%S %p IST')} · MCQ completed means evaluated + submitted, not necessarily passed.")

# Limit the dashboard to the latest upcoming matchday, plus candidates uploaded
# after November 1 who may not have booked that matchday yet.
booking_rows = view[view["Slot Date"].fillna("").astype(str).ne("")].copy()
booking_rows["Matchday Date"] = booking_rows["Slot Date"].map(date_label)
available_dates = sorted(d for d in booking_rows["Matchday Date"].unique().tolist() if d)
today_label = datetime.now(IST).strftime("%Y-%m-%d")
upcoming_dates = [d for d in available_dates if d >= today_label]
latest_matchday = max(upcoming_dates) if upcoming_dates else (max(available_dates) if available_dates else "")
upload_cutoff = f"{datetime.now(IST).year}-11-01"
scope = st.radio("Dashboard date scope", ["Latest matchday + recent uploads", "All available dates", "Reporting date range"], horizontal=True, index=2)
report_range = scope == "Reporting date range"
report_start = report_end = None
if report_range:
    default_end = datetime.now(IST).date()
    default_start = default_end.replace(day=1)
    dates = st.date_input("Reporting period (IST)", value=(default_start, default_end), min_value=datetime(2000, 1, 1).date(), max_value=datetime(2100, 12, 31).date(), format="DD/MM/YYYY")
    if len(dates) != 2:
        st.info("Select both dates to calculate the reporting statistics.")
        st.stop()
    report_start, report_end = (d.isoformat() for d in dates)
all_dates = scope != "Latest matchday + recent uploads"
if all_dates:
    view = view.copy()
    view["Counted Slot Booking?"] = view["Slot Date"].fillna("").astype(str).str.strip().ne("")
    st.caption("Showing all available candidate-contest records, including historical uploads and retained slot bookings.")
else:
    if latest_matchday:
        latest_matchday_display = datetime.strptime(latest_matchday, "%Y-%m-%d").strftime("%d %b %Y") if len(latest_matchday) == 10 and latest_matchday[4] == "-" else latest_matchday
        st.caption(f"Showing jobseekers booked for the latest matchday ({latest_matchday_display}) and jobseekers uploaded after 1 Nov {datetime.now(IST).year}.")
        view = view[
            (view["Slot Date"].map(date_label) == latest_matchday)
            | (view["Platform Upload Date"].fillna("").astype(str) > upload_cutoff)
        ].copy()
    else:
        st.caption(f"No synced slot dates found. Showing jobseekers uploaded after 1 Nov {datetime.now(IST).year}.")
        view = view[view["Platform Upload Date"].fillna("").astype(str) > upload_cutoff].copy()
    # Recent uploads can retain older candidate-level bookings; count only the selected matchday.
    view["Counted Slot Booking?"] = view["Slot Date"].map(date_label).eq(latest_matchday) if latest_matchday else False
    completed_rows = view["MCQ Status"].eq("evaluated") & view["Submitted (IST)"].fillna("").astype(str).ne("")
    has_slot = view["Slot Date"].fillna("").astype(str).ne("")
    latest_booked = view["Counted Slot Booking?"]
    view.loc[completed_rows & latest_booked, "Status"] = "🟢 MCQ + slot booked"
    view.loc[completed_rows & has_slot & ~latest_booked, "Status"] = "🟣 MCQ completed + other-date slot booked"
    view.loc[completed_rows & ~has_slot, "Status"] = "🟠 MCQ completed only"
    view.loc[~completed_rows & latest_booked, "Status"] = "🔵 Latest slot booked, MCQ pending"
    view.loc[~completed_rows & has_slot & ~latest_booked, "Status"] = "🟣 Other-date slot booked, MCQ pending"
    booking_rows = view[view["Slot Date"].fillna("").astype(str).ne("")].copy()
    booking_rows["Matchday Date"] = booking_rows["Slot Date"].map(date_label)

st.subheader("Global dashboard filters")
st.caption("All filters below apply to overall statistics, contest summaries, slot breakdowns and CSV exports.")
statuses = ["All"] + sorted(view["Status"].dropna().unique().tolist())
status_filter = st.selectbox("Filter by status", statuses)
mcq_filter = st.selectbox("MCQ given", ["All", "Yes", "No"])
search = st.text_input("Search name, email, phone, location, recruiter or Jobseeker ID")
filtered = view.copy()
if status_filter != "All":
    filtered = filtered[filtered["Status"] == status_filter]
if mcq_filter != "All":
    filtered = filtered[filtered["MCQ Given?"] == mcq_filter]
if search:
    columns = ["Name", "Email", "Phone Number", "Jobseeker Location", "Recruiter Name", "Jobseeker ID"]
    filtered = filtered[filtered[columns].fillna("").astype(str).apply(lambda col: col.str.contains(search, case=False, regex=False)).any(axis=1)]
filterable = [c for c in filtered.columns if c not in {"Counted Slot Booking?", "_Upload Dates"}]
with st.expander("Additional global column filters"):
    chosen = st.multiselect("Columns to filter", filterable, key="col_filter_cols")
    text_ops = ["is one of", "contains", "does not contain", "equals", "starts with", "ends with", "matches regex", "is empty", "is not empty"]
    num_ops = ["between", "≥", "≤", "="]
    date_columns = {"Platform Upload Date", "MCQ Completed Date", "Slot Date", "MCQ Started (IST)", "Submitted (IST)"}

    def filter_dates(series, column):
        if column in {"MCQ Started (IST)", "Submitted (IST)"}:
            return pd.to_datetime(series, format="%d %b %Y %I:%M %p", errors="coerce").dt.normalize()
        return pd.to_datetime(series.map(date_label), format="%Y-%m-%d", errors="coerce").dt.normalize()

    for col in chosen:
        series = view[col]
        left, right = st.columns([1, 2])
        if col in date_columns:
            op = left.selectbox(col, ["Between dates", "is empty", "is not empty"], key=f"date_op_{col}")
            dates = filter_dates(filtered[col], col)
            if op == "is empty":
                filtered = filtered[filtered[col].fillna("").astype(str).str.strip().eq("")]
            elif op == "is not empty":
                filtered = filtered[filtered[col].fillna("").astype(str).str.strip().ne("")]
            else:
                valid = filter_dates(series, col).dropna()
                if valid.empty:
                    right.info("No valid dates available for this column.")
                    filtered = filtered.iloc[0:0]
                else:
                    start = valid.min().date()
                    end = valid.max().date()
                    bounds = right.date_input(
                        f"{col}: From – To", value=(start, end),
                        min_value=start, max_value=end,
                        format="DD/MM/YYYY", key=f"date_range_{col}"
                    )
                    if len(bounds) == 2:
                        filtered = filtered[dates.between(pd.Timestamp(bounds[0]), pd.Timestamp(bounds[1]), inclusive="both")]
                    else:
                        right.info("Select an end date to apply this range.")
            continue
        numeric = pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)
        op = left.selectbox(col, num_ops + text_ops[7:] if numeric else text_ops, key=f"op_{col}")
        text = series.fillna("").astype(str)
        ftext = filtered[col].fillna("").astype(str)
        if op == "is empty":
            filtered = filtered[ftext.str.strip() == ""]
        elif op == "is not empty":
            filtered = filtered[ftext.str.strip() != ""]
        elif numeric:
            nums = pd.to_numeric(filtered[col], errors="coerce")
            lo, hi = float(series.min()), float(series.max())
            if op == "between":
                a, b = right.slider("Range", lo, hi, (lo, hi), key=f"val_{col}") if lo < hi else (lo, hi)
                filtered = filtered[nums.between(a, b)]
            else:
                v = right.number_input("Value", value=lo, key=f"val_{col}")
                filtered = filtered[{"≥": nums >= v, "≤": nums <= v, "=": nums == v}[op]]
        elif op == "is one of":
            options = sorted(text.unique().tolist())
            picked = right.multiselect("Values", options, key=f"val_{col}")
            if picked:
                filtered = filtered[ftext.isin(picked)]
        else:
            val = right.text_input("Value", key=f"val_{col}")
            if val:
                if op == "contains":
                    mask = ftext.str.contains(val, case=False, regex=False)
                elif op == "does not contain":
                    mask = ~ftext.str.contains(val, case=False, regex=False)
                elif op == "equals":
                    mask = ftext.str.lower() == val.lower()
                elif op == "starts with":
                    mask = ftext.str.lower().str.startswith(val.lower())
                elif op == "ends with":
                    mask = ftext.str.lower().str.endswith(val.lower())
                else:
                    try:
                        mask = ftext.str.contains(val, case=False, regex=True)
                    except Exception:
                        right.error("Invalid regex")
                        mask = pd.Series(True, index=ftext.index)
                filtered = filtered[mask]

st.subheader("Overall statistics (filtered)")
# Official contest population: membership only, all stages and dates.
official_members = pd.DataFrame([
    {"Contest": data[0].get(sid(m.get("contestId")), sid(m.get("contestId"))),
     "Contest ID": sid(m.get("contestId")), "Jobseeker ID": sid(m.get("jobSeekerId"))}
    for m in data[1] if m.get("contestId") and m.get("jobSeekerId")
], columns=["Contest", "Contest ID", "Jobseeker ID"]).drop_duplicates(["Contest ID", "Jobseeker ID"])
official_members = official_members[official_members["Contest"].isin(selected)]
uploaded = filtered["_Upload Dates"].map(bool)
attempted = filtered["MCQ Given?"].eq("Yes")
completed = filtered["MCQ Status"].eq("evaluated") & filtered["Submitted (IST)"].fillna("").astype(str).ne("")
booked = filtered["Counted Slot Booking?"]
if report_range:
    uploaded = filtered["_Upload Dates"].map(lambda days: any(report_start <= d <= report_end for d in days))
    started_dates = pd.to_datetime(filtered["MCQ Started (IST)"], format="%d %b %Y %I:%M %p", errors="coerce").dt.strftime("%Y-%m-%d")
    attempted = attempted & started_dates.fillna("").between(report_start, report_end)
    completed = completed & filtered["MCQ Completed Date"].fillna("").between(report_start, report_end)
    booked = booked & filtered["Slot Date"].map(date_label).between(report_start, report_end)
    st.caption("Unique jobseekers and total contest profiles are based on official jobSeekerContests memberships, irrespective of date or stage. A jobseeker in multiple contests counts once in unique jobseekers and once per contest in total contest profiles. Remaining metrics use their own event dates and additional filters.")
else:
    st.caption("Total jobseekers is the unique all-time population across selected contests, regardless of date, stage or other filters.")

metrics = [
    ("Unique jobseekers (all stages)", official_members["Jobseeker ID"].nunique()),
    ("Total contest profiles", len(official_members)),
    ("MCQ attempted", int(attempted.sum())),
    ("MCQ completed", int(completed.sum())),
    ("Slots booked", int(booked.sum())),
]
for column, (label, value) in zip(st.columns(5), metrics):
    column.metric(label, value)
# Export precisely the rows used by each MCQ metric, preserving contest-level duplicates.
mcq_export_columns = [c for c in ["Jobseeker ID", "Name", "Email", "Phone Number", "Contest", "Contest ID", "Recruiter Name", "Platform Upload Date", "MCQ Status", "Score (%)", "MCQ Started (IST)", "Submitted (IST)", "Slot Date", "Slot Time"] if c in filtered.columns]
completed_export = filtered.loc[completed, mcq_export_columns]
attempted_export = filtered.loc[attempted, mcq_export_columns]
export_left, export_right = st.columns(2)
export_left.download_button(f"Download MCQ attempted list ({len(attempted_export)})", attempted_export.to_csv(index=False).encode("utf-8-sig"), file_name="mcq_attempted_filtered.csv", mime="text/csv", key="download_attempted_exact")
export_right.download_button(f"Download MCQ completed list ({len(completed_export)})", completed_export.to_csv(index=False).encode("utf-8-sig"), file_name="mcq_completed_filtered.csv", mime="text/csv", key="download_completed_exact")
st.caption(f"Unique jobseekers in attempted list: {attempted_export['Jobseeker ID'].nunique()} · Unique jobseekers in completed list: {completed_export['Jobseeker ID'].nunique()}")
st.subheader("Contest-wise MCQ summary (filtered)")
summary = pd.concat([
    official_members.groupby("Contest")["Jobseeker ID"].nunique().rename("Total_Jobseekers"),
    filtered.loc[completed].groupby("Contest").size().rename("MCQ_Completed"),
    filtered.loc[booked].groupby("Contest").size().rename("Slots_Booked"),
], axis=1).reindex(list(dict.fromkeys(selected))).fillna(0).astype(int).rename_axis("Contest").reset_index()
st.dataframe(summary, hide_index=True, use_container_width=True)
st.subheader("Bookings by date (filtered)" if all_dates else "Bookings by latest matchday (filtered)")
selected_bookings = filtered[booked].copy()
selected_bookings["Matchday Date"] = selected_bookings["Slot Date"].map(date_label)
if selected_bookings.empty:
    st.info("No synced slot bookings match the selected filters.")
else:
    slots = selected_bookings.groupby(["Matchday Date", "Slot Time"], dropna=False).agg(
        Candidates=("Jobseeker ID", "nunique"),
    ).reset_index().sort_values(["Matchday Date", "Slot Time"])
    slots["Matchday Date"] = slots["Matchday Date"].map(lambda d: datetime.strptime(d, "%Y-%m-%d").strftime("%d %b %Y") if len(d) == 10 and d[4] == "-" else d)
    st.dataframe(slots, hide_index=True, use_container_width=True)


st.subheader("Candidate-level tracker")
display_filtered = filtered.loc[uploaded | attempted | completed | booked] if report_range else filtered
display_filtered = display_filtered.drop(columns=["Counted Slot Booking?", "_Upload Dates"], errors="ignore")
st.caption(f"Showing {len(display_filtered)} of {len(view)} rows")
st.dataframe(display_filtered, hide_index=True, use_container_width=True, height=470)
st.download_button("Download filtered CSV", display_filtered.to_csv(index=False).encode("utf-8-sig"), file_name=f"hh_multi_contest_mcq_{datetime.now(IST).strftime('%Y%m%d_%H%M')}.csv", mime="text/csv")
st.caption("A candidate may appear once per contest. Slot bookings are read from recruiterAddProfiles.jobseekerDetails.phygitalData and matched by contest ID + jobseeker ID. Missing profile source/recruiter fields remain blank rather than inferred.")
