import pandas as pd
import numpy as np
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import streamlit as st
import gspread
from google.oauth2.service_account import Credentials
import json, hashlib, time, pathlib, urllib.parse, re, requests, html
from datetime import timedelta
import smtplib
from email.message import EmailMessage
import base64
from io import BytesIO
from PIL import Image

# ══════════════════════════════════════════════════════════════════════════════════
#  PAGE CONFIG
# ══════════════════════════════════════════════════════════════════════════════════
st.set_page_config(
    page_title="In-Store Requests Dashboard",
    page_icon="💊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ══════════════════════════════════════════════════════════════════════════════════
#  PERSISTENCE & PRE-SEEDED USER DATABASE
# ══════════════════════════════════════════════════════════════════════════════════
_DATA_FILE = pathlib.Path(__file__).parent / ".dashboard_data.json"

@st.cache_data(ttl=300, show_spinner=False)
def _load_store_cached() -> dict:
    default_store = {"requests": [], "overrides": {}, "login_logs": []}
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            try:
                ws = client.open("AlDawaa Tickets Data").worksheet("System_State")
                val = ws.acell('A1').value
                if val:
                    loaded = json.loads(val)
                    if "requests" in loaded: default_store["requests"] = loaded["requests"]
                    if "overrides" in loaded: default_store["overrides"] = loaded["overrides"]
                    if "login_logs" in loaded: default_store["login_logs"] = loaded["login_logs"]
            except gspread.exceptions.WorksheetNotFound:
                sheet = client.open("AlDawaa Tickets Data")
                ws = sheet.add_worksheet(title="System_State", rows="2", cols="2")
                ws.update_acell('A1', json.dumps(default_store))
    except Exception as e:
        print(f"Store load error: {e}")
    return default_store

def _load_store() -> dict:
    import copy
    return copy.deepcopy(_load_store_cached())

_STORE_MAX_CHARS = 49000      # a Google Sheets cell holds at most 50,000 characters

def _store_payload() -> str:
    store = st.session_state.store
    logs = store.get("login_logs", [])
    if len(logs) > 150: store["login_logs"] = logs[-150:]
    s = json.dumps(store, ensure_ascii=False, separators=(",", ":"))
    if len(s) > _STORE_MAX_CHARS and store.get("login_logs"):
        store["login_logs"] = store["login_logs"][-30:]
        s = json.dumps(store, ensure_ascii=False, separators=(",", ":"))
    return s

def _save_store() -> bool:
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            payload = _store_payload()
            if len(payload) > _STORE_MAX_CHARS:
                raise ValueError(f"system state is too large ({len(payload):,} chars, cell limit is 50,000)")
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            ws = client.open("AlDawaa Tickets Data").worksheet("System_State")
            ws.update_acell('A1', payload)
            _load_store_cached.clear()
            st.session_state.pop("_store_save_err", None)
            return True
    except Exception as e:
        print(f"Store save error: {e}")
        st.session_state["_store_save_err"] = str(e)[:300]
        st.error(f"⚠️ فشل حفظ الإعدادات: {str(e)[:300]}")
    return False
def _hash(pw: str) -> str: return hashlib.sha256(pw.encode()).hexdigest()

def format_sheet_date_val(val):
    s = str(val).strip()
    if not s or s.lower() in ("nan", "none", "n/a"):
        return ""
    if re.fullmatch(r"\d{5}", s):
        try:
            dt = pd.to_datetime(int(s), unit="D", origin="1899-12-30")
            return dt.strftime("%Y-%m-%d")
        except Exception:
            return s
    return s

def parse_drive_link(raw_url):
    raw_url = str(raw_url).strip()
    if "drive.google.com" in raw_url:
        try:
            match = re.search(r'/d/([a-zA-Z0-9_-]+)', raw_url)
            if not match: match = re.search(r'id=([a-zA-Z0-9_-]+)', raw_url)
            if match: return f"https://drive.google.com/thumbnail?id={match.group(1)}&sz=w500"
        except: return raw_url
    return raw_url

# ══════════════════════════════════════════════════════════════════════════════════
#  GOOGLE SHEETS SYNC HELPERS
# ══════════════════════════════════════════════════════════════════════════════════
def update_sheet_password(uname: str, new_pass: str):
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            ws = client.open("AlDawaa Tickets Data").worksheet("Users")
            cell = ws.find(str(uname), in_column=1)
            if cell: 
                hashed_pwd = hashlib.sha256(str(new_pass).encode()).hexdigest()
                ws.update_cell(cell.row, 2, hashed_pwd)
    except Exception as e: st.error(f"Error updating password: {e}")

def update_sheet_profile(uname: str, profile_data: dict):
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            ws = client.open("AlDawaa Tickets Data").worksheet("Users")
            cell = ws.find(str(uname), in_column=1)
            if cell:
                row = cell.row
                ws.update_cell(row, 6, str(profile_data.get('photo', '')))
                ws.update_cell(row, 7, str(profile_data.get('grad_year', '')))
                ws.update_cell(row, 8, str(profile_data.get('join_cc', '')))
                ws.update_cell(row, 9, str(profile_data.get('join_team', '')))
                ws.update_cell(row, 10, str(profile_data.get('bio', '')))
                ws.update_cell(row, 12, str(profile_data.get('personal_email', '')))
    except Exception: pass

def add_user_to_sheet(uname, pwd, role, dname, aname):
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            ws = client.open("AlDawaa Tickets Data").worksheet("Users")
            hashed_pwd = hashlib.sha256(str(pwd).encode()).hexdigest()
            ws.append_row([str(uname), hashed_pwd, str(role), str(dname), str(aname or ""), "", "", "", "", "", ""])
    except Exception as e: st.error(f"Error adding user: {e}")

def delete_user_from_sheet(uname: str):
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            ws = client.open("AlDawaa Tickets Data").worksheet("Users")
            cell = ws.find(str(uname), in_column=1)
            if cell: ws.delete_rows(cell.row)
    except Exception: pass

def update_user_role_dname_aname_sheet(uname, role, dname, aname):
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            ws = client.open("AlDawaa Tickets Data").worksheet("Users")
            cell = ws.find(str(uname), in_column=1)
            if cell:
                row = cell.row
                if dname: ws.update_cell(row, 4, str(dname))
                ws.update_cell(row, 5, str(aname or ""))
                ws.update_cell(row, 3, str(role))
    except Exception: pass

def encode_profile_photo_b64(uploaded_file) -> str:
    img = Image.open(uploaded_file).convert("RGB")
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = max(0, int((h - side) * 0.2))
    img = img.crop((left, top, left + side, top + side)).resize((220, 220), Image.Resampling.LANCZOS)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=75, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    if len(b64) > 45000:
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=50, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"

def update_sheet_user_photo(uname: str, photo_str: str) -> bool:
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            ws = client.open("AlDawaa Tickets Data").worksheet("Users")
            cell = ws.find(str(uname), in_column=1)
            if cell:
                ws.update_cell(cell.row, 6, str(photo_str))
                return True
    except Exception as e:
        st.error(f"Error saving photo: {e}")
    return False

def send_performance_email(to_email, agent_name, html_content, date_range_str, admin_name="Team Leader"):
    try:
        if "smtp" in st.secrets and "email" in st.secrets["smtp"] and "password" in st.secrets["smtp"]:
            sender_email = st.secrets["smtp"]["email"]
            sender_password = st.secrets["smtp"]["password"]
            msg = EmailMessage()
            msg['Subject'] = f"📊 Your Performance Report ({date_range_str})"
            msg['From'] = f"{admin_name} <{sender_email}>"
            msg['To'] = to_email
            
            msg.set_content(f"Dear {agent_name},\n\nPlease view this email in an HTML-compatible client.")
            msg.add_alternative(html_content, subtype='html')
            
            with smtplib.SMTP('smtp.gmail.com', 587) as server:
                server.starttls()
                server.login(sender_email, sender_password)
                server.send_message(msg)
            return True
        return False
    except Exception: return False

def send_custom_html_email(to_email, subject_txt, html_body_txt, plain_body_txt="Please view this email in an HTML-compatible client.", admin_name="Team Leader"):
    try:
        if "smtp" in st.secrets and "email" in st.secrets["smtp"] and "password" in st.secrets["smtp"]:
            sender_email = st.secrets["smtp"]["email"]
            sender_password = st.secrets["smtp"]["password"]
            msg = EmailMessage()
            msg['Subject'] = subject_txt
            msg['From'] = f"{admin_name} <{sender_email}>"
            msg['To'] = to_email
            msg.set_content(plain_body_txt)
            msg.add_alternative(html_body_txt, subtype='html')
            with smtplib.SMTP('smtp.gmail.com', 587) as server:
                server.starttls()
                server.login(sender_email, sender_password)
                server.send_message(msg)
            return True
        return False
    except Exception:
        return False

def send_approval_email(to_email, name, uid, admin_name="Team Leader"):
    try:
        if "smtp" in st.secrets and "email" in st.secrets["smtp"] and "password" in st.secrets["smtp"]:
            sender_email = st.secrets["smtp"]["email"]
            sender_password = st.secrets["smtp"]["password"]
            msg = EmailMessage()
            msg['Subject'] = "✅ AlDawaa Dashboard Access Approved"
            msg['From'] = f"{admin_name} <{sender_email}>"
            msg['To'] = to_email
            dashboard_url = str(st.secrets.get("app", {}).get("url", "https://approvals-team.streamlit.app")).strip()   # optional override: [app] url = "..." in secrets
            body = f"Dear {name},\n\nYour request to access the AlDawaa In-Store Requests Dashboard has been successfully approved.\n\nHere are your login credentials:\n- Username / ID: {uid}\n- Temporary Password: {uid}\n\n(Note: You will be required to set a new, secure password upon your first login).\n\nYou can access the dashboard via the link below:\n{dashboard_url}\n\nBest regards,\n{admin_name}"
            msg.set_content(body)
            with smtplib.SMTP('smtp.gmail.com', 587) as server:
                server.starttls()
                server.login(sender_email, sender_password)
                server.send_message(msg)
            return True
        return False
    except Exception: return False

# ══════════════════════════════════════════════════════════════════════════════════
#  CSS  — WORLD-CLASS EXECUTIVE SAAS DESIGN SYSTEM (LIGHT & DARK MODE)
# ══════════════════════════════════════════════════════════════════════════════════
if "dark_mode" not in st.session_state:
    st.session_state.dark_mode = False

_is_dark = st.session_state.dark_mode

_css_vars = """
    --bg: #0b1120;
    --surface: #111827;
    --surface-2: #1e293b;
    --ink: #f8fafc;
    --ink-2: #cbd5e1;
    --muted: #94a3b8;
    --line: #1f2937;
    --brand: #3b82f6;
    --brand-hover: #2563eb;
    --brand-soft: rgba(59, 130, 246, 0.15);
    --shadow: 0 4px 20px -2px rgba(0, 0, 0, 0.45);
    --shadow-hover: 0 12px 28px -4px rgba(0, 0, 0, 0.6);
    --table-head: #1e293b;
    --table-hover: #1e293b;
""" if _is_dark else """
    --bg: #f8fafc;
    --surface: #ffffff;
    --surface-2: #f1f5f9;
    --ink: #0f172a;
    --ink-2: #334155;
    --muted: #64748b;
    --line: #e2e8f0;
    --brand: #2563eb;
    --brand-hover: #1d4ed8;
    --brand-soft: #eff6ff;
    --shadow: 0 1px 3px rgba(15, 23, 42, 0.04), 0 4px 12px rgba(15, 23, 42, 0.03);
    --shadow-hover: 0 12px 24px -8px rgba(15, 23, 42, 0.12), 0 4px 8px -2px rgba(15, 23, 42, 0.04);
    --table-head: #f8fafc;
    --table-hover: #f8fafc;
"""

st.markdown(f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Cairo:wght@500;600;700;800&family=Inter:wght@400;500;600;700;800&display=swap');

:root {{
{_css_vars}
}}

html, body, .stApp, [class*="css"], button, input, select, textarea {{
    font-family: 'Inter', 'Cairo', system-ui, -apple-system, sans-serif !important;
}}
.stApp {{
    background: var(--bg) !important;
    color: var(--ink) !important;
}}
.block-container {{
    padding-top: 1.1rem !important;
    padding-left: 1.5rem !important;
    padding-right: 1.5rem !important;
    padding-bottom: 1.5rem !important;
    max-width: 100% !important;
}}
[data-testid="stHeader"] {{ background: transparent !important; }}
hr {{ border-color: var(--line) !important; margin: 1.5rem 0 !important; }}

h1 {{ font-size: 2rem !important; font-weight: 800 !important; color: var(--ink) !important; letter-spacing: -0.025em; }}
h2 {{ font-size: 1.55rem !important; font-weight: 800 !important; color: var(--ink) !important; letter-spacing: -0.02em; }}
h3 {{ font-size: 1.2rem !important; font-weight: 700 !important; color: var(--ink) !important; letter-spacing: -0.01em; }}
h4 {{ font-size: 1.02rem !important; font-weight: 700 !important; color: var(--ink-2) !important; }}
.stApp p, .stApp span, .stApp label {{ color: var(--ink-2); font-size: 0.94rem; }}

/* ── Executive Hero Header ── */
.exec-header {{
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 16px;
    padding: 1.25rem 1.6rem;
    margin-bottom: 1.4rem;
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 1rem;
    box-shadow: var(--shadow);
}}
.exec-title-wrap {{ display: flex; align-items: center; gap: 0.9rem; }}
.exec-icon {{
    width: 46px; height: 46px; border-radius: 12px;
    background: linear-gradient(135deg, #2563eb, #4f46e5);
    display: flex; align-items: center; justify-content: center;
    font-size: 1.4rem; color: #fff;
    box-shadow: 0 6px 14px -4px rgba(37, 99, 235, 0.45);
}}
.exec-title {{ font-size: 1.35rem !important; font-weight: 800 !important; color: var(--ink) !important; line-height: 1.2; }}
.exec-sub {{ font-size: 0.85rem !important; color: var(--muted) !important; font-weight: 500 !important; margin-top: 2px; }}
.exec-pills {{ display: flex; align-items: center; gap: 0.6rem; flex-wrap: wrap; }}
.status-pill {{
    display: inline-flex; align-items: center; gap: 6px;
    padding: 5px 12px; border-radius: 999px;
    font-size: 0.78rem !important; font-weight: 700 !important;
    background: var(--brand-soft); color: var(--brand) !important;
    border: 1px solid rgba(37, 99, 235, 0.2);
}}
.live-dot {{
    width: 8px; height: 8px; border-radius: 50%; background: #10b981;
    box-shadow: 0 0 0 3px rgba(16, 185, 129, 0.25);
    display: inline-block;
}}

/* ── Clean Adaptive Sidebar (Light & Dark) ── */
[data-testid="stSidebar"] {{
    background: var(--surface) !important;
    border-right: 1px solid var(--line) !important;
}}
[data-testid="stSidebar"] h1, [data-testid="stSidebar"] h2, [data-testid="stSidebar"] h3 {{
    color: var(--ink) !important;
    font-size: 1.05rem !important;
}}
[data-testid="stSidebar"] p, [data-testid="stSidebar"] span {{
    color: var(--ink-2) !important;
}}
[data-testid="stSidebar"] label p {{
    font-size: 0.74rem !important; font-weight: 700 !important;
    text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted) !important;
}}
[data-testid="stSidebar"] hr {{
    border-color: var(--line) !important;
}}

/* ── Bento Grid Containers ── */
[data-testid="stVerticalBlockBorderWrapper"] {{
    background: var(--surface) !important;
    border: 1px solid var(--line) !important;
    border-radius: 16px !important;
    padding: 1rem 1.2rem !important;
    box-shadow: var(--shadow) !important;
    margin-bottom: 1rem !important;
}}

/* ── Action Bar Tabs (Matching Reference Design) ── */
[data-testid="stTabs"] [role="tablist"] {{
    display: flex !important;
    align-items: center !important;
    flex-wrap: nowrap !important;
    gap: 8px !important;
    background: var(--surface) !important;
    padding: 0 12px 0 0 !important;
    border-radius: 10px !important;
    border: 1px solid var(--line) !important;
    box-shadow: var(--shadow) !important;
    margin-bottom: 1.2rem !important;
    overflow-x: auto !important;
    overflow-y: hidden !important;
}}
[data-testid="stTabs"] [data-baseweb="tab"] {{
    height: 44px !important;
    background: transparent !important;
    color: var(--ink-2) !important;
    font-weight: 600 !important;
    font-size: 0.86rem !important;
    padding: 0 14px !important;
    border-radius: 0 !important;
    border: none !important;
    white-space: nowrap !important;
    flex-shrink: 0 !important;
    transition: background-color 0.15s ease, color 0.15s ease;
}}
[data-testid="stTabs"] [data-baseweb="tab"] p {{
    color: var(--ink-2) !important;
    font-weight: 600 !important;
    margin: 0 !important;
}}
[data-testid="stTabs"] [data-baseweb="tab"]:hover {{
    background: var(--surface-2) !important;
    color: var(--ink) !important;
}}
[data-testid="stTabs"] [data-baseweb="tab"]:hover p {{
    color: var(--ink) !important;
}}
[data-testid="stTabs"] [aria-selected="true"] {{
    background: #2563eb !important;
    color: #ffffff !important;
    border-radius: 8px 0 0 8px !important;
    border-bottom: 3px solid #dc2626 !important;
    box-shadow: 0 2px 6px rgba(37, 99, 235, 0.25) !important;
}}
[data-testid="stTabs"] [aria-selected="true"] p,
[data-testid="stTabs"] [aria-selected="true"] span {{
    color: #ffffff !important;
    font-weight: 700 !important;
}}
[data-testid="stTabs"] [data-baseweb="tab-highlight"] {{
    display: none !important;
}}

/* ── Inputs & Buttons ── */
.stTextInput input, .stNumberInput input, .stSelectbox select, .stDateInput input, [data-baseweb="select"] > div {{
    background: var(--surface) !important;
    border: 1px solid var(--line) !important;
    color: var(--ink) !important;
    border-radius: 10px !important;
    font-weight: 500 !important;
    font-size: 0.92rem !important;
}}
.stTextInput input:focus {{
    border-color: var(--brand) !important;
    box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.15) !important;
}}
.stButton > button, [data-testid="stFormSubmitButton"] > button {{
    background: linear-gradient(135deg, var(--brand), #4f46e5) !important;
    border: none !important;
    color: #ffffff !important;
    border-radius: 10px !important;
    font-weight: 600 !important;
    font-size: 0.92rem !important;
    padding: 0.55rem 1.25rem !important;
    box-shadow: 0 4px 12px -2px rgba(37, 99, 235, 0.35);
    transition: all 0.18s ease !important;
}}
.stButton > button:hover, [data-testid="stFormSubmitButton"] > button:hover {{
    transform: translateY(-1px);
    box-shadow: 0 8px 18px -4px rgba(37, 99, 235, 0.45);
}}

/* ── World-Class KPI Cards ── */
.kpi-container {{
    position: relative;
    border-radius: 14px;
    padding: 1.15rem 1.2rem 1.45rem;
    text-align: left;
    min-height: 118px;
    display: flex;
    flex-direction: column;
    justify-content: center;
    margin-bottom: 1rem;
    background: var(--surface) !important;
    border: 1px solid var(--line) !important;
    box-shadow: var(--shadow);
    transition: transform 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease;
    overflow: hidden;
}}
.kpi-container:hover {{
    transform: translateY(-3px);
    box-shadow: var(--shadow-hover);
    border-color: var(--brand) !important;
}}
.kpi-label {{
    font-size: 0.72rem !important;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin-bottom: 0.45rem;
    font-weight: 700 !important;
    color: var(--muted) !important;
}}
.kpi-value {{
    font-size: 1.65rem !important;
    font-weight: 800 !important;
    letter-spacing: -0.025em;
    color: var(--ink) !important;
    font-variant-numeric: tabular-nums;
    justify-content: flex-start !important;
}}
.card-primary {{ border-left: 4px solid #2563eb !important; }}
.card-neutral {{ border-left: 4px solid #64748b !important; }}
.card-success {{ border-left: 4px solid #10b981 !important; }}
.card-danger  {{ border-left: 4px solid #ef4444 !important; }}

/* ── Login & Sections ── */
.login-wrap {{
    max-width: 440px; margin: 4.5rem auto 0; padding: 2.5rem 2.2rem 1.5rem;
    background: var(--surface); border: 1px solid var(--line); border-radius: 20px;
    box-shadow: var(--shadow-hover);
}}
.login-title {{ font-size: 1.75rem !important; font-weight: 800 !important; text-align: center; margin-bottom: 0.35rem; color: var(--ink); }}
.login-sub {{ font-size: 0.92rem !important; text-align: center; color: var(--muted); margin-bottom: 1.8rem; font-weight: 500 !important; }}

.badge {{ display:inline-block; font-size:0.68rem !important; border-radius:999px; padding:3px 10px; margin-left:6px; font-weight:700; letter-spacing:0.05em; }}
.badge-admin  {{ background:rgba(37,99,235,0.12); border:1px solid rgba(37,99,235,0.3); color:#3b82f6; }}
.badge-expert {{ background:rgba(16,185,129,0.12); border:1px solid rgba(16,185,129,0.3); color:#10b981; }}
.badge-supervisor {{ background:rgba(245,158,11,0.12); border:1px solid rgba(245,158,11,0.3); color:#f59e0b; }}
.req-pending  {{ background:rgba(245,158,11,0.1); border:1px solid rgba(245,158,11,0.35); border-radius:10px; padding:0.85rem 1.2rem; margin-bottom:0.8rem; color:var(--ink); font-size:0.9rem; }}
.section-card {{ background:var(--surface); border:1px solid var(--line); border-radius:14px; padding:1.5rem 1.8rem; margin-bottom:1.2rem; box-shadow: var(--shadow); }}
.profile-card {{
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 16px;
    padding: 1.35rem 1.2rem;
    margin-bottom: 1.1rem;
    box-shadow: var(--shadow);
    text-align: center;
}}
.profile-img {{
    width: 112px;
    height: 112px;
    border-radius: 50%;
    object-fit: cover;
    object-position: top;
    border: 3px solid var(--brand);
    padding: 2px;
    margin: 0 auto 0.75rem;
    display: block;
}}
.profile-name {{ font-size: 1.12rem; font-weight: 800; color: var(--ink); margin-bottom: 0.2rem; }}
.profile-role {{ font-size: 0.78rem; font-weight: 700; color: var(--muted); margin-bottom: 0.9rem; }}
.profile-detail {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 8px;
    padding: 0.42rem 0.2rem;
    border-bottom: 1px solid var(--line);
    font-size: 0.84rem;
    color: var(--ink-2);
    text-align: left;
}}
.profile-detail b {{ color: var(--ink); font-weight: 700; word-break: break-word; text-align: right; }}
.profile-bio {{
    margin-top: 0.85rem;
    padding-top: 0.65rem;
    font-size: 0.84rem;
    font-style: italic;
    color: var(--muted);
}}

/* ── Dynamic Responsive Tables & Typography ── */
html, body, .stApp, [class*="css"], button, input, select, textarea {{
    font-size: clamp(13px, 0.85vw, 15.5px);
}}
h1 {{ font-size: clamp(1.45rem, 2.2vw, 2.05rem) !important; }}
h2 {{ font-size: clamp(1.2rem, 1.75vw, 1.6rem) !important; }}
h3 {{ font-size: clamp(1.02rem, 1.3vw, 1.25rem) !important; }}
h4 {{ font-size: clamp(0.92rem, 1.05vw, 1.05rem) !important; }}
.stApp p, .stApp span, .stApp label {{ font-size: clamp(0.8rem, 0.92vw, 0.96rem); }}

.scorecard-container {{
    width: 100%; overflow-x: auto; margin: 0.85rem 0 1.6rem;
    border-radius: 14px; box-shadow: var(--shadow); border: 1px solid var(--line);
    background: var(--surface);
    -webkit-overflow-scrolling: touch;
}}
.scorecard-container table {{
    width: 100%;
    min-width: 780px;
    border-collapse: collapse;
    background: var(--surface);
    table-layout: auto;
}}
.scorecard-container th {{
    position: sticky; top: 0; z-index: 2;
    background-color: var(--table-head) !important; color: var(--muted) !important;
    font-weight: 700 !important;
    font-size: clamp(0.64rem, 0.72vw, 0.78rem) !important;
    text-transform: uppercase; letter-spacing: 0.03em;
    text-align: center !important;
    padding: clamp(7px, 0.75vw, 12px) clamp(5px, 0.55vw, 10px) !important;
    border-bottom: 1px solid var(--line);
    white-space: normal;
    line-height: 1.25;
}}
.scorecard-container td {{
    text-align: center !important;
    padding: clamp(6px, 0.65vw, 11px) clamp(5px, 0.55vw, 10px) !important;
    font-size: clamp(0.72rem, 0.84vw, 0.9rem) !important;
    border-bottom: 1px solid var(--line);
    color: var(--ink-2);
    font-variant-numeric: tabular-nums;
    line-height: 1.3;
}}
.scorecard-container tr:hover td {{ background-color: var(--table-hover); }}
.scorecard-container td:first-child {{
    font-weight: 700 !important;
    text-align: left !important;
    padding-left: clamp(8px, 0.9vw, 14px) !important;
    color: var(--ink);
    max-width: clamp(135px, 16vw, 240px);
    word-break: break-word;
}}

@media (max-width: 1200px) {{
    .block-container {{
        padding-left: 0.75rem !important;
        padding-right: 0.75rem !important;
    }}
    .scorecard-container table {{
        min-width: 680px;
    }}
}}

@media (max-width: 768px) {{
    .exec-header {{
        padding: 0.9rem 1rem !important;
    }}
    .scorecard-container table {{
        min-width: 600px;
    }}
}}

""", unsafe_allow_html=True)

_plot_tpl = "plotly_dark" if _is_dark else "plotly_white"
_plot_font = "#f8fafc" if _is_dark else "#1e293b"
THEME = dict(template=_plot_tpl, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", font_color=_plot_font, font_family="Inter, Cairo, sans-serif", barcornerradius=8)

# ══════════════════════════════════════════════════════════════════════════════════
#  GLOBALS & CONFIGURATIONS
# ══════════════════════════════════════════════════════════════════════════════════
DAYS_AR = {"Saturday": "Saturday", "Sunday": "Sunday", "Monday": "Monday", "Tuesday": "Tuesday", "Wednesday": "Wednesday", "Thursday": "Thursday", "Friday": "Friday"}

OFFICIAL_EXPERTS = ["Ahmed El-Kholy", "Doaa Abdalnasser Rizk Mohamed", "Ahmed Kadry", "Amr El-Sayed", "Eslam Ramadan", "Mohamed Abdelmageed", "Mohamed Khalifa", "Yahia Ali Shafei"]

EXPERT_ID_MAP = {"Ahmed El-Kholy": "50107", "Ahmed Kadry": "50399", "Doaa Abdalnasser Rizk Mohamed": "50562", "Amr El-Sayed": "50187", "Eslam Ramadan": "50461", "Mohamed Abdelmageed": "50274", "Mohamed Khalifa": "50476", "Yahia Ali Shafei": "50114"}

AGENT_ALIASES = {
    "mohamed abdelmajid": "Mohamed Abdelmageed", 
    "mohamed el-sayed": "Mohamed Abdelmageed", 
    "محمد عبد المجيد": "Mohamed Abdelmageed", 
    "محمد السيد عبد المجيد": "Mohamed Abdelmageed", 
    "محمد السيد": "Mohamed Abdelmageed", 
    "50274": "Mohamed Abdelmageed", 
    "احمد الخولى": "Ahmed El-Kholy", 
    "أحمد الخولي": "Ahmed El-Kholy", 
    "احمد الخولي": "Ahmed El-Kholy", 
    "50107": "Ahmed El-Kholy", 
    "يحي علي شافعي": "Yahia Ali Shafei", 
    "يحيي علي شافعي": "Yahia Ali Shafei", 
    "50114": "Yahia Ali Shafei", 
    "عمرو محمد السيد": "Amr El-Sayed", 
    "50187": "Amr El-Sayed", 
    "أحمد محمد قدري": "Ahmed Kadry", 
    "احمد محمد قدري": "Ahmed Kadry", 
    "احمد قدري": "Ahmed Kadry", 
    "50399": "Ahmed Kadry", 
    "إسلام رمضان خليل": "Eslam Ramadan", 
    "أصلان رمضان خليل": "Eslam Ramadan", 
    "اسلام رمضان": "Eslam Ramadan", 
    "50461": "Eslam Ramadan", 
    "محمد خليفة جاب الله": "Mohamed Khalifa", 
    "محمد خليفه جاب الله": "Mohamed Khalifa", 
    "محمد خليفة": "Mohamed Khalifa", 
    "محمد خليفه": "Mohamed Khalifa", 
    "50476": "Mohamed Khalifa", 
    "doaa abdalnasser rizk mohamed": "Doaa Abdalnasser Rizk Mohamed",
    "doaa abdelnasser rizk mohamed": "Doaa Abdalnasser Rizk Mohamed",
    "doaa abdelnasser": "Doaa Abdalnasser Rizk Mohamed",
    "doaa abdalnasser": "Doaa Abdalnasser Rizk Mohamed",
    "دعاء عبد الناصر رزق محمد": "Doaa Abdalnasser Rizk Mohamed",
    "دعاء عبدالناصر رزق محمد": "Doaa Abdalnasser Rizk Mohamed",
    "دعاء عبد الناصر": "Doaa Abdalnasser Rizk Mohamed",
    "دعاء عبدالناصر": "Doaa Abdalnasser Rizk Mohamed",
    "50562": "Doaa Abdalnasser Rizk Mohamed",
    "محمد شحته عبدالنبي مصطفي": "Muhammad Shehta", 
    "50228": "Muhammad Shehta"
}
EXCLUSION_LIST = ['off', 'اوف', 'أوف', 'راحة', 'annual', 'v', 'a', 'vacation', 'casual', 'عارضة', 'عارضه', 'عارضة علي الحساب', 'resign', 'استقالة', 'مستقيل', 'sick', 'مرضي', 'مرضى', 'غياب', 'أجازة حج', 'اجازة حج', 'حالة وفاة', 'انقطاع', 'nan', 'none', '']

from decimal import Decimal, ROUND_HALF_UP

def _egp(v):
    return f"{int(Decimal(str(round(float(v), 6))).quantize(Decimal('1'), rounding=ROUND_HALF_UP)):,} EGP"

def _calc_incentive(ach_pct, qual_pct):
    q_clamped = min(100.0, max(0.0, float(qual_pct)))
    a_clamped = max(0.0, float(ach_pct))
    return round(min(2500.0 * (a_clamped / 100.0), 2500.0) + (600.0 * (q_clamped / 100.0)), 4)

def _calc_weighted_rank_metrics(ach_pct, qual_pct):
    """Quality-Gated Count + Quality Rank Index:
    - Tier 1 (Gold): Quality >= 98% and Achievement >= 100%
    - Tier 2 (Standard): Quality >= 90%
    - Tier 3 (Review): Quality < 90%
    Score (base 100): 50% Quality + 50% Count Achievement (capped at 130%)."""
    q = min(100.0, max(0.0, float(qual_pct)))
    a = max(0.0, float(ach_pct))
    tier = 1 if (q >= 98.0 and a >= 100.0) else (2 if q >= 90.0 else 3)
    q_pts = q * 0.50
    a_pts = min(a, 130.0) * 0.50
    return tier, round(q_pts + a_pts, 2)

def normalize_expert_name(name):
    if pd.notna(name): name = re.sub(r'^\d+\s*-\s*', '', str(name).strip())
    n_lower = str(name).lower().strip()
    if n_lower in AGENT_ALIASES: return AGENT_ALIASES[n_lower]
    id_to_name = {v: k for k, v in EXPERT_ID_MAP.items()}
    if name in id_to_name: return id_to_name[name]
    return str(name).strip()

def time_to_minutes(s):
    if pd.isna(s) or str(s).strip() in ["", "nan", "none"]: return np.nan
    # If the value comes as a float from unformatted Google Sheets (fraction of a day)
    try:
        val = float(s)
        return val * 1440.0 # 24 hours * 60 minutes
    except ValueError:
        pass
    # Fallback for string format "h:mm:ss"
    try: 
        p = str(s).strip().split(":")
        return int(p[0]) * 60 + int(p[1])
    except: return np.nan

def fmt_m(v):
    if pd.isna(v) or v <= 0: return "00:00:00"
    t = int(round(v * 60))
    return f"{t // 3600:02d}:{(t % 3600) // 60:02d}:{t % 60:02d}"

def assign_time_tier(m):
    if m <= 5: return "Under 5 Mins"
    if m <= 10: return "5-10 Mins"
    if m <= 15: return "10-15 Mins"
    if m <= 30: return "15-30 Mins"
    if m <= 45: return "30-45 Mins"
    if m <= 60: return "45-60 Mins"
    return "Over 1 Hour"

def calc_change(curr, prev):
    if pd.isna(curr): curr = 0
    if pd.isna(prev): prev = 0
    if prev == 0: return np.nan if curr > 0 else 0.0
    return ((curr - prev) / prev) * 100.0

def _make_sparkline_svg(values, color="#3b82f6"):
    if not values or len(values) < 2:
        return ""
    vals = [float(v) if pd.notna(v) else 0.0 for v in values]
    mn, mx = min(vals), max(vals)
    span = (mx - mn) if mx != mn else 1.0
    w, h = 76, 22
    pts = []
    for i, v in enumerate(vals):
        x = (i / (len(vals) - 1)) * w
        y = h - ((v - mn) / span) * (h - 4) - 2
        pts.append(f"{x:.1f},{y:.1f}")
    poly = " ".join(pts)
    return f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" style="position:absolute; bottom:9px; left:14px; opacity:0.85;"><polyline fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" points="{poly}"/></svg>'

def kpi_colored(label, value, cls, change=None, inverse=False, neutral=False, icon="", spark=None):
    change_html = ""
    spark_color = "#2563eb" if "primary" in cls else ("#10b981" if "success" in cls else ("#ef4444" if "danger" in cls else "#64748b"))
    if change is not None:
        if pd.isna(change):
            change_html = f'<div style="position: absolute; bottom: 8px; right: 10px; font-size: 0.76rem; padding: 2px 8px; border-radius: 12px; font-weight: 700; color: #94a3b8; background-color: rgba(148,163,184,0.15);">N/A</div>'
        else:
            if neutral: color, arrow = "#64748b", ("▲" if change > 0 else ("▼" if change < 0 else "−"))
            else:
                if change > 0: arrow, color = "▲", ("#dc2626" if inverse else "#16a34a")
                elif change < 0: arrow, color = "▼", ("#16a34a" if inverse else "#dc2626")
                else: arrow, color = "−", "#94a3b8"
            bg_color = color + "18"
            change_html = f'<div style="position: absolute; bottom: 8px; right: 10px; font-size: 0.76rem; padding: 2px 8px; border-radius: 12px; font-weight: 700; color: {color}; background-color: {bg_color};">{arrow} {abs(change):.1f}%</div>'
    icon_html = f'<div style="position:absolute; top:10px; right:12px; font-size:1.05rem; opacity:0.85;">{icon}</div>' if icon else ""
    spark_html = _make_sparkline_svg(spark, spark_color) if spark else ""
    return (f'<div class="kpi-container {cls}">{icon_html}<div class="kpi-label">{label}</div><div class="kpi-value" style="display:flex; align-items:center; justify-content:flex-start; flex-wrap:wrap; gap:6px; margin-bottom:10px;">{value}</div>{spark_html}{change_html}</div>')

# ══════════════════════════════════════════════════════════════════════════════════
#  DATA LOADER (LOAD ACTIVE LIVE USERS DIRECTLY FROM SHEET)
# ══════════════════════════════════════════════════════════════════════════════════
@st.cache_data(ttl=300, show_spinner="Syncing database tables…")
def load_data_master():
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
        else:
            return pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), {}
        
        client = gspread.authorize(creds)
        sheet = client.open("AlDawaa Tickets Data")
        all_dfs, roster_df, out_req_df, df_quality, df_bonus_raw, df_achievements = [], pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame()
        fetched_users = {}
        
        TICKET_TAB = re.compile(r"^\d{2}-\d{4}$")
        for ws in sheet.worksheets():
            title = ws.title.strip()
            t_lower = title.lower()
            
            # 🛑 Skip every "Archive YYYY - MM" tab to prevent lag (loaded on demand by year)
            if t_lower.startswith("archive"):
                continue
                
            data = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
            if len(data) < 2: continue
            if t_lower == "working days": roster_df = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]]); continue
            elif "out" in t_lower and "req" in t_lower: out_req_df = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]]); continue
            elif t_lower == "quality issues": df_quality = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]]); continue
            elif t_lower == "bonus": df_bonus_raw = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]]); continue
            elif t_lower in ["achievements", "great achievements", "الإنجازات"]: df_achievements = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]]); continue
            elif t_lower == "users":
                df_u = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]])
                for _, row in df_u.iterrows():
                    if pd.notna(row.iloc[0]) and str(row.iloc[0]).strip():
                        u_key = str(row.iloc[0]).strip().lower()

                        raw_pwd = str(row.iloc[1]).strip()
                        # If it looks like a SHA256 hash (64 hex chars), use it directly. Otherwise, hash it (legacy support).
                        if len(raw_pwd) == 64 and all(c in '0123456789abcdefABCDEF' for c in raw_pwd):
                            final_hash = raw_pwd.lower()
                        else:
                            final_hash = hashlib.sha256(raw_pwd.encode()).hexdigest()
                        
                        def _clean_text_field(v):
                            if pd.isna(v): return ""
                            s = format_sheet_date_val(v).strip()
                            if not s or s.lower() in ("nan", "none"): return ""
                            if s.startswith("data:image") or len(s) > 120: return ""
                            return s

                        _f_val = str(row.iloc[5]).strip() if len(row) > 5 and pd.notna(row.iloc[5]) else ""
                        _g_val = str(row.iloc[6]).strip() if len(row) > 6 and pd.notna(row.iloc[6]) else ""
                        _raw_photo = _f_val if (_f_val and _f_val.lower() not in ["nan", "none", "n/a"]) else (_g_val if (_g_val.startswith("data:image") or "drive.google.com" in _g_val) else "")
                        fetched_users[u_key] = {
                            "username": u_key,
                            "password_hash": final_hash,
                            "role": str(row.iloc[2]).strip().lower(),
                            "display_name": str(row.iloc[3]).strip(),
                            "agent_name": str(row.iloc[4]).strip() if str(row.iloc[4]).strip() not in ['','none','nan'] else None,
                            "photo": parse_drive_link(_raw_photo) if _raw_photo else "",
                            "grad_year": _clean_text_field(row.iloc[6]) if len(row) > 6 else "",
                            "join_cc": format_sheet_date_val(row.iloc[7]) if len(row) > 7 and pd.notna(row.iloc[7]) else "",
                            "join_team": format_sheet_date_val(row.iloc[8]) if len(row) > 8 and pd.notna(row.iloc[8]) else "",
                            "bio": str(row.iloc[9]).strip() if len(row) > 9 and pd.notna(row.iloc[9]) else "",
                            "personal_email": str(row.iloc[11]).strip() if len(row) > 11 and pd.notna(row.iloc[11]) else ""
                        }
                continue
                
            if not TICKET_TAB.match(title): continue # 🛑 Skip any unknown tab
            
            dft = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]])
            mp = {}; seen = set()
            for col in dft.columns:
                cl = col.lower(); t = None
                if "id" in cl and "req" in cl: t = "Request ID"
                elif "date" in cl: t = "Request Date"
                elif "type" in cl: t = "Request Type"
                elif "status" in cl and "count" in cl: t = "Status Count"
                elif "status" in cl: t = "Status"
                elif "assigned" in cl or "agent" in cl: t = "Assigned By"
                elif "response" in cl and "take" in cl: t = "Response Take"
                elif "request" in cl and "take" in cl: t = "Request Take"
                elif "email" in cl or "special" in cl: t = "Is Special Request(By Email)"
                elif "hic" in cl or "insurance" in cl: t = "HIC"
                elif "store" in cl or "branch" in cl or "pharmacy" in cl: t = "Store ID"
                elif "reopen" in cl: t = "Is Reopen"
                if t and t not in seen: mp[col] = t; seen.add(t)
            dft.rename(columns=mp, inplace=True)
            all_dfs.append(dft)
        
        if not all_dfs: return pd.DataFrame(), roster_df, out_req_df, df_quality, pd.DataFrame(), pd.DataFrame(), fetched_users
            
        df = pd.concat(all_dfs, ignore_index=True, sort=False).replace("", np.nan)
        for c in ["Request ID", "Request Date", "Request Type", "Status", "Status Count", "Request Take", "Response Take", "Assigned By", "Is Special Request(By Email)", "HIC", "Is Reopen"]:
            if c not in df.columns: df[c] = np.nan
        if "Store ID" not in df.columns: df["Store ID"] = "Unknown"

        df["Status"]       = df["Status"].fillna("Unknown")
        df["Status Count"] = pd.to_numeric(df["Status Count"], errors="coerce").fillna(0).astype(int)
        df["Request Type"] = df["Request Type"].fillna("Unknown Type")
        df["HIC"]          = df["HIC"].fillna("Unknown")
        df["Assigned By"]  = df["Assigned By"].fillna("Unassigned").astype(str).str.strip().apply(normalize_expert_name)
        df["Store ID"]     = df["Store ID"].fillna("Unknown").astype(str).str.strip()
        
        # If dates come as unformatted serial numbers from Google Sheets
        nums = pd.to_numeric(df["Request Date"], errors='coerce')
        dates_from_nums = pd.to_datetime(nums, unit="D", origin="1899-12-30")
        dates_from_strs = pd.to_datetime(df["Request Date"], errors='coerce')
        dp = dates_from_nums.fillna(dates_from_strs)
        
        df["Request Date"], df["Date Only"], df["Hour"], df["Day Name"] = dp, dp.dt.date, dp.dt.hour.fillna(0).astype(int), dp.dt.day_name().fillna("Unknown")
        if "Request Take" in df.columns: df["Request Take (min)"] = df["Request Take"].apply(time_to_minutes)
        if "Response Take" in df.columns: df["Response Take (min)"] = df["Response Take"].apply(time_to_minutes)
        df["Is Reopen"] = (df["Is Reopen"].astype(str).str.strip().str.lower() == "yes")
        df["Is Email"] = (df["Is Special Request(By Email)"].astype(str).str.strip().str.lower() == "yes")
            
        return df, roster_df, out_req_df, df_quality, df_bonus_raw, df_achievements, fetched_users
    except Exception as e:
        st.error(f"⚠️ خطأ فادح في سحب البيانات من Google Sheets: {str(e)}")
        return pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), pd.DataFrame(), {}


# ══════════════════════════════════════════════════════════════════════════════════
#  ARCHIVE LOADER (ANY YEAR: tabs named "Archive YYYY - MM", loaded on demand)
# ══════════════════════════════════════════════════════════════════════════════════
@st.cache_data(ttl=86400, show_spinner=False)
def load_archive_year(year):
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        if "gspread" in st.secrets and "credentials" in st.secrets["gspread"]:
            creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
            client = gspread.authorize(creds)
            sheet = client.open("AlDawaa Tickets Data")
            
            archive_dfs = []
            for ws in sheet.worksheets():
                title = ws.title.strip()
                if title.lower().startswith(f"archive {year}"):
                    data = ws.get_all_values(value_render_option="UNFORMATTED_VALUE")
                    if len(data) > 1:
                        df = pd.DataFrame(data[1:], columns=[str(c).strip() for c in data[0]])
                        mp = {}; seen = set()
                        for col in df.columns:
                            cl = str(col).lower(); t = None
                            if "id" in cl and "req" in cl: t = "Request ID"
                            elif "date" in cl: t = "Request Date"
                            elif "type" in cl: t = "Request Type"
                            elif "status" in cl and "count" in cl: t = "Status Count"
                            elif "status" in cl: t = "Status"
                            elif "assigned" in cl or "agent" in cl: t = "Assigned By"
                            elif "response" in cl and "take" in cl: t = "Response Take"
                            elif "request" in cl and "take" in cl: t = "Request Take"
                            elif "email" in cl or "special" in cl: t = "Is Special Request(By Email)"
                            elif "hic" in cl or "insurance" in cl: t = "HIC"
                            elif "store" in cl or "branch" in cl or "pharmacy" in cl: t = "Store ID"
                            elif "reopen" in cl: t = "Is Reopen"
                            if t and t not in seen: mp[col] = t; seen.add(t)
                        df.rename(columns=mp, inplace=True)
                        archive_dfs.append(df)
            
            if not archive_dfs:
                return pd.DataFrame()
                
            df25 = pd.concat(archive_dfs, ignore_index=True, sort=False).replace("", np.nan)
            
            for c in ["Request ID", "Request Date", "Request Type", "Status", "Status Count", "Request Take", "Response Take", "Assigned By", "Is Special Request(By Email)", "HIC", "Is Reopen"]:
                if c not in df25.columns: df25[c] = np.nan
            if "Store ID" not in df25.columns: df25["Store ID"] = "Unknown"
            
            df25["Status"]       = df25["Status"].fillna("Unknown")
            df25["Status Count"] = pd.to_numeric(df25["Status Count"], errors="coerce").fillna(0).astype(int)
            df25["Request Type"] = df25["Request Type"].fillna("Unknown Type")
            df25["HIC"]          = df25["HIC"].fillna("Unknown")
            df25["Assigned By"]  = df25["Assigned By"].fillna("Unassigned").astype(str).str.strip().apply(normalize_expert_name)
            df25["Store ID"]     = df25["Store ID"].fillna("Unknown").astype(str).str.strip()
            
            nums = pd.to_numeric(df25["Request Date"], errors='coerce')
            dates_from_nums = pd.to_datetime(nums, unit="D", origin="1899-12-30")
            dates_from_strs = pd.to_datetime(df25["Request Date"], errors='coerce')
            dp25 = dates_from_nums.fillna(dates_from_strs)
            
            df25["Request Date"], df25["Date Only"], df25["Hour"], df25["Day Name"] = dp25, dp25.dt.date, dp25.dt.hour.fillna(0).astype(int), dp25.dt.day_name().fillna("Unknown")
            if "Request Take" in df25.columns: df25["Request Take (min)"] = df25["Request Take"].apply(time_to_minutes)
            if "Response Take" in df25.columns: df25["Response Take (min)"] = df25["Response Take"].apply(time_to_minutes)
            df25["Is Reopen"] = (df25["Is Reopen"].astype(str).str.strip().str.lower() == "yes")
            df25["Is Email"] = (df25["Is Special Request(By Email)"].astype(str).str.strip().str.lower() == "yes")
            
            return df25
    except Exception:
        pass
    return pd.DataFrame()

# ══════════════════════════════════════════════════════════════════════════════════
#  AUTO-SYNC: monthly attendance file  →  'Working Days' tab   (replaces the manual copy/paste)
#  Call-center month = 11th → 10th. The file is named after the month in which the period ENDS,
#  e.g. «حضور ديسمبر 2026» = 11-Nov-2026 → 10-Dec-2026.
# ══════════════════════════════════════════════════════════════════════════════════
import datetime as _dt

_AR_MONTHS = {"يناير":1,"فبراير":2,"مارس":3,"ابريل":4,"مايو":5,"يونيو":6,"يوليو":7,"اغسطس":8,"سبتمبر":9,"اكتوبر":10,"نوفمبر":11,"ديسمبر":12}
_EN_MONTHS = {m:i for i, m in enumerate(["january","february","march","april","may","june","july","august","september","october","november","december"], 1)}
_DATE_HDR = re.compile(r"(\d{1,2})-([A-Za-z]+)-(\d{4})")

def _att_today():
    try:
        from zoneinfo import ZoneInfo
        return _dt.datetime.now(ZoneInfo("Africa/Cairo")).date()
    except Exception:
        return (_dt.datetime.utcnow() + _dt.timedelta(hours=2)).date()

def _att_period_from_title(title):
    t = re.sub(r"[أإآ]", "ا", str(title)).lower()
    y = re.search(r"(20\d{2})", t)
    if not y: return None
    year, month = int(y.group(1)), None
    for name, num in {**_AR_MONTHS, **_EN_MONTHS}.items():
        if name in t: month = num; break
    if not month: return None
    end = _dt.date(year, month, 10)
    start = _dt.date(year - 1, 12, 11) if month == 1 else _dt.date(year, month - 1, 11)
    return start, end

def _hdr_date(h):
    m = _DATE_HDR.search(str(h))
    if not m: return None
    for fmt in ("%d %B %Y", "%d %b %Y"):
        try: return _dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", fmt).date()
        except ValueError: continue
    return None


def _hdr_date_old(h):
    m = _DATE_HDR.search(str(h))
    if not m: return None
    try: return _dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%d %B %Y").date()
    except ValueError: return None

def _fmt_hdr(d): return f"{d:%A} {d.day}-{d:%B}-{d.year}"          # e.g. "Wednesday 2-December-2026"

def _sync_working_days(client, today):
    """Pure logic (testable). Works like a VLOOKUP: every row in 'Working Days' (our team) looks up its ID in the attendance file.
    No rows are ever added. Returns (ok, message, changed_cells)."""
    # 1) find the attendance file whose 11th→10th period contains today (else the latest past one)
    files = []
    for f in client.list_spreadsheet_files():
        title = f.get("name") or f.get("title") or ""
        if "حضور" not in title and "attendance" not in title.lower(): continue
        p = _att_period_from_title(title)
        if p: files.append({"title": title, "id": f["id"], "start": p[0], "end": p[1]})
    files.sort(key=lambda x: x["end"])
    if not files: return False, "No attendance file found — share the monthly file/folder with the service account (name like «حضور ديسمبر 2026»).", 0
    inside = [f for f in files if f["start"] <= today <= f["end"]]
    past = [f for f in files if f["end"] < today]
    src = inside[-1] if inside else (past[-1] if past else files[0])

    # 2) read the attendance tab
    ss_a = client.open_by_key(src["id"])
    ws_a = next((w for w in ss_a.worksheets() if w.title.strip() == "الحضور والانصراف"), ss_a.sheet1)
    a = ws_a.get_all_values()
    if len(a) < 2: return False, f"«{src['title']}» is empty.", 0
    ah = [str(h).strip().lower() for h in a[0]]
    if "id" not in ah: return False, f"«{src['title']}»: no ID column.", 0
    a_id = ah.index("id"); a_name = ah.index("name") if "name" in ah else None; a_team = ah.index("team") if "team" in ah else None
    a_dates = {i: d for i, h in enumerate(a[0]) if (d := _hdr_date(h))}
    att = {}                                                            # ID -> {date: value}
    for r in a[1:]:
        g = lambda i: str(r[i]).strip() if (i is not None and i < len(r)) else ""
        emp = g(a_id)
        if emp: att[emp] = {"team": g(a_team), "name": g(a_name), "vals": {d: re.sub(r"\s+", " ", g(i)) for i, d in a_dates.items()}}
    if not att or not a_dates: return False, f"«{src['title']}»: no employees/dates parsed.", 0

    # 3) read 'Working Days' (the dashboard's roster tab)
    ss_w = client.open("AlDawaa Tickets Data")
    ws_w = ss_w.worksheet("Working Days")
    w = ws_w.get_all_values()
    if not w: return False, "'Working Days' tab is empty.", 0
    wh = [str(h).strip() for h in w[0]]
    wl = [h.lower() for h in wh]
    if "id" not in wl: return False, "'Working Days': no ID column.", 0
    w_id = wl.index("id")
    w_cols = {d: i for i, h in enumerate(wh) if (d := _hdr_date(h))}   # date -> 0-based col
    if not w_cols: return False, "'Working Days': no date columns.", 0

    # 4) add missing date columns to the right (the header is one continuous daily timeline)
    last_d, last_c = max(w_cols), w_cols[max(w_cols)]
    period_end = max(a_dates.values())
    new_hdr = {}
    d = last_d
    while d < period_end:
        d += _dt.timedelta(days=1); last_c += 1; w_cols[d] = last_c; new_hdr[last_c] = _fmt_hdr(d)

    # 5) rows: match by ID, append new employees at the bottom
    rows_by_id = {}
    for ri, r in enumerate(w[1:], start=2):
        k = str(r[w_id]).strip() if w_id < len(r) else ""
        if k and k not in rows_by_id: rows_by_id[k] = ri
    missing = [k for k in rows_by_id if k not in att]                           # IDs in Working Days but not in the attendance file
    att = {k: v for k, v in att.items() if k in rows_by_id}                     # VLOOKUP: Working Days rows drive the lookup
    if not att: return False, f"None of the IDs in 'Working Days' were found in «{src['title']}».", 0
    miss_txt = f" · not found in attendance file: {', '.join(missing[:6])}" if missing else ""
    if not inside: miss_txt += f" · ⚠️ no attendance file covers {today} (used «{src['title']}») — share the new month file with the service account"
    n_rows = len(w); new_rows = []

    # 6) build the date block (never overwrite existing history with blanks)
    dates = sorted(d for d in a_dates.values() if d in w_cols)
    c0, c1 = min(w_cols[d] for d in dates), max(w_cols[d] for d in dates)
    changed = 0; block = []
    for ri in range(2, n_rows + 1):
        old = w[ri - 1] if ri - 1 < len(w) else []
        line = [str(old[c]).strip() if c < len(old) else "" for c in range(c0, c1 + 1)]
        emp = next((e for e, rr in rows_by_id.items() if rr == ri), None)
        if emp and emp in att:
            for d in dates:
                v = att[emp]["vals"].get(d, "")
                c = w_cols[d] - c0
                if v and line[c] != v: line[c] = v; changed += 1
        block.append(line)
    if not changed and not new_hdr and not new_rows:
        return True, f"Working Days already up to date with «{src['title']}».{miss_txt}", 0

    # 7) write (RAW keeps "11:00 AM" etc. as text, exactly like the pasted values)
    from gspread.utils import rowcol_to_a1 as _a1
    if c1 + 1 > ws_w.col_count: ws_w.add_cols(c1 + 1 - ws_w.col_count)
    if n_rows > ws_w.row_count: ws_w.add_rows(n_rows - ws_w.row_count)
    data = []
    if new_hdr:
        hc0, hc1 = min(new_hdr), max(new_hdr)
        data.append({"range": f"{_a1(1, hc0 + 1)}:{_a1(1, hc1 + 1)}", "values": [[new_hdr[c] for c in range(hc0, hc1 + 1)]]})
    for (ri, team, name, emp) in new_rows:
        data.append({"range": f"A{ri}:C{ri}", "values": [[team, name, emp]]})
    data.append({"range": f"{_a1(2, c0 + 1)}:{_a1(n_rows, c1 + 1)}", "values": block})
    ws_w.batch_update(data, value_input_option="RAW")
    return True, f"Synced «{src['title']}» → Working Days: {changed} cells updated, {len(new_hdr)} new date columns.{miss_txt}", changed

@st.cache_data(ttl=86400, show_spinner=False)
def auto_sync_working_days():
    """Runs at most once a day (and again when an admin presses 'Refresh Master Tables')."""
    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
        creds = Credentials.from_service_account_info(json.loads(st.secrets["gspread"]["credentials"]), scopes=scopes)
        ok, msg, changed = _sync_working_days(gspread.authorize(creds), _att_today())
        if changed: load_data_master.clear()
        return {"ok": ok, "msg": msg, "changed": changed}
    except Exception as e:
        return {"ok": False, "msg": f"{type(e).__name__}: {e}", "changed": 0}

_sync_status = auto_sync_working_days()

df_raw, df_roster, df_out_req, df_quality, df_bonus_raw, df_achievements, fetched_users = load_data_master()

# ==========================================
# FAILSAFE: Initialize core dataframes globally to prevent NameError
# ==========================================
df = pd.DataFrame()
df_prev_all = pd.DataFrame()

# Ensure mandatory columns exist to avoid KeyErrors during filtering
mandatory_cols = ["Request ID", "Request Date", "Date Only", "Request Type", "Status", "Status Count", "Request Take", "Response Take", "Assigned By", "Is Special Request(By Email)", "HIC", "Store ID", "Hour", "Day Name", "Request Take (min)", "Response Take (min)", "Is Email", "Is Reopen"]
for col in mandatory_cols:
    if col not in df_raw.columns:
        df_raw[col] = np.nan

# ── On-demand archive: load "Archive YYYY" tabs only when the requested range reaches before the live tabs ──
_MAIN_MIN_DATE = df_raw["Date Only"].dropna().min() if not df_raw.empty else None
_LOADED_ARCH_YEARS = set()

def _with_archive(df_base, d_start, d_end):
    if _MAIN_MIN_DATE is None or pd.isna(_MAIN_MIN_DATE) or d_start >= _MAIN_MIN_DATE:
        return df_base
    out = df_base
    for yr in range(d_start.year, min(d_end.year, _MAIN_MIN_DATE.year) + 1):
        if yr in _LOADED_ARCH_YEARS: continue
        with st.spinner(f"📦 جاري جلب أرشيف {yr} (لأول مرة فقط)..."):
            arch = load_archive_year(yr)
        _LOADED_ARCH_YEARS.add(yr)
        if not arch.empty: out = pd.concat([out, arch], ignore_index=True)
    return out

# ══════════════════════════════════════════════════════════════════════════════════
#  SESSION STATE & SECURE PERSISTENT LOGIN
# ══════════════════════════════════════════════════════════════════════════════════
SESSION_DURATION_HOURS = 12  

import hmac
def _auth_secret():
    s = st.secrets.get("auth", {}).get("secret")
    if s: return str(s)
    cred = st.secrets.get("gspread", {}).get("credentials", "")      # private -> safe fallback if auth.secret is missing
    return hashlib.sha256(("aldawaa-session|" + str(cred)).encode()).hexdigest() if cred else None

def generate_signed_token(uname: str, exp_timestamp: str) -> str:
    secret = _auth_secret()
    if not secret: return ""
    return hmac.new(secret.encode(), f"{uname}|{exp_timestamp}".encode(), "sha256").hexdigest()

st.session_state.store = _load_store()
st.session_state.db_users = fetched_users

if "authenticated" not in st.session_state:
    st.session_state.authenticated, st.session_state.username, st.session_state.role = False, None, None
    if "usr" in st.query_params and "tok" in st.query_params and "exp" in st.query_params:
        q_usr, q_tok, q_exp = st.query_params["usr"], st.query_params["tok"], st.query_params["exp"]
        try: is_expired = int(time.time()) > int(q_exp)
        except ValueError: is_expired = True
        if not is_expired and q_tok and hmac.compare_digest(generate_signed_token(q_usr, q_exp), q_tok):
            st.session_state.username = q_usr
            st.session_state.authenticated = True

if "page" not in st.session_state: st.session_state.page = "dashboard"
if "force_onboard" not in st.session_state: st.session_state.force_onboard = False
if "view_request_form" not in st.session_state: st.session_state.view_request_form = False

if st.session_state.authenticated and st.session_state.username not in st.session_state.db_users:
    for k in ("authenticated", "username", "role", "page", "force_onboard"): st.session_state.pop(k, None)
    st.rerun()
elif st.session_state.authenticated:
    st.session_state.role = st.session_state.db_users[st.session_state.username]["role"]

def requests_list() -> list: return st.session_state.store["requests"]
def overrides()     -> dict: return st.session_state.store["overrides"]
def me()            -> str:  return st.session_state.username
def is_admin()      -> bool: return st.session_state.role == "admin"
def cur_user()      -> dict: return st.session_state.db_users.get(me(), {})
def agent_name_of(uname: str) -> str: return st.session_state.db_users.get(uname, {}).get("agent_name")
def my_agent_name() -> str: return agent_name_of(me())
def pending_count() -> int: return sum(1 for r in requests_list() if r["status"] == "pending")

def push_request(uname, rtype, new_value):
    requests_list().append({"id": int(time.time() * 1000), "requester": uname, "type": rtype, "new_value": new_value, "status": "pending", "ts": time.strftime("%Y-%m-%d %H:%M")})
    _save_store()

def reject_request(req_id):
    for r in requests_list():
        if r["id"] == req_id and r["status"] == "pending": r["status"] = "rejected"; _save_store(); return True
    return False

# ══════════════════════════════════════════════════════════════════════════════════
#  LOGIN GATE WITH TOTAL BAN SINK
# ══════════════════════════════════════════════════════════════════════════════════
if not st.session_state.authenticated:
    st.markdown("""<div class='login-wrap'><div class='login-title'>💊 Dashboard Login</div><div class='login-sub'>In-Store Requests · AlDawaa</div></div>""", unsafe_allow_html=True)
    _, lc, _ = st.columns([1, 1.4, 1])
    with lc:
        if not st.session_state.view_request_form:
            inp_u = st.text_input("Username / ID", placeholder="Enter ID", key="li_u")
            inp_p = st.text_input("Password", type="password", placeholder="Enter password", key="li_p")
            if "failed_attempts" not in st.session_state: st.session_state.failed_attempts = 0
            if "lockout_time" not in st.session_state: st.session_state.lockout_time = 0
            
            if st.session_state.failed_attempts >= 5 and time.time() < st.session_state.lockout_time:
                remaining = int((st.session_state.lockout_time - time.time()) / 60)
                st.error(f"❌ حساب مغلق مؤقتاً بسبب كثرة المحاولات الفاشلة. الرجاء المحاولة بعد {remaining} دقيقة.")
            elif st.button("🔐 Login", use_container_width=True):
                uname = inp_u.strip().lower()
                if uname in st.session_state.db_users and st.session_state.db_users[uname]["password_hash"] == _hash(inp_p):
                    st.session_state.failed_attempts = 0 # Reset on success
                    if "login_logs" not in st.session_state.store: st.session_state.store["login_logs"] = []
                    st.session_state.store["login_logs"].append({"Timestamp": time.strftime('%Y-%m-%d %H:%M:%S'), "Username": uname, "Display Name": st.session_state.db_users[uname]["display_name"], "Role": st.session_state.db_users[uname]["role"]})
                    _save_store()
                    
                    st.session_state.username = uname
                    st.session_state.role = st.session_state.db_users[uname]["role"]
                    st.session_state.authenticated = True
                    
                    exp_time = str(int(time.time()) + (SESSION_DURATION_HOURS * 3600))
                    st.query_params["usr"] = uname
                    st.query_params["exp"] = exp_time
                    st.query_params["tok"] = generate_signed_token(uname, exp_time)
                    
                    if inp_u.strip() == inp_p.strip() and st.session_state.role != "admin":
                        st.session_state.force_onboard = True
                    st.rerun()
                else:
                    st.session_state.failed_attempts += 1
                    if st.session_state.failed_attempts >= 5:
                        st.session_state.lockout_time = time.time() + 900 # 15 minutes lockout
                        st.error("❌ تم قفل الحساب مؤقتاً لمدة 15 دقيقة لدواعي أمنية.")
                        st.rerun()
                    else:
                        st.error(f"❌ بيانات غير صحيحة. المحاولات المتبقية: {5 - st.session_state.failed_attempts}")
            st.write("")
            if st.button("🆕 Request Dashboard Access", use_container_width=True):
                st.session_state.view_request_form = True; st.rerun()
        else:
            st.markdown("### 📝 System Access Request Form")
            req_name = st.text_input("Full Name *", placeholder="Enter your full name")
            req_id = st.text_input("Employee ID / Shift Code *", placeholder="Enter your employee ID")
            req_email = st.text_input("Email (Gmail) *", placeholder="example@gmail.com") 
            if st.button("📤 Submit Request to Leader", use_container_width=True):
                if req_name.strip() and req_id.strip() and req_email.strip():
                    uid = req_id.strip().lower()
                    push_request(uid, "new_account", json.dumps({"name": req_name.strip(), "id": uid, "email": req_email.strip()}))
                    st.success(f"✅ Request sent successfully! You will receive an email once approved by Team Leader Mohammed Shehta.")
                    time.sleep(2.5)
                    st.session_state.view_request_form = False; st.rerun()
                else: st.error("❌ Please fill in all required fields (*)")
            if st.button("⬅️ Back to Login Page", use_container_width=True): st.session_state.view_request_form = False; st.rerun()
    st.stop()

if st.session_state.force_onboard:
    st.markdown("## ⚙️ Mandatory Password Update Required")
    st.info("🚨 This is your first login or your account was reset. Please set a new secure password.")
    _, ob_col, _ = st.columns([1, 1.5, 1])
    with ob_col:
        st.markdown("<div class='section-card'>", unsafe_allow_html=True)
        with st.form("onboard_pass_form"):
            new_ob1 = st.text_input("New Password", type="password")
            new_ob2 = st.text_input("Confirm New Password", type="password")
            if st.form_submit_button("💾 Save Password & Enter Dashboard", use_container_width=True):
                if new_ob1 != new_ob2: st.error("❌ Passwords do not match.")
                elif len(new_ob1) < 6: st.error("❌ Password must be at least 6 characters.")
                else:
                    uname = st.session_state.username
                    update_sheet_password(uname, new_ob1)
                    st.session_state.force_onboard = False
                    st.success("✅ Password successfully updated in Master Database!"); time.sleep(1.5); st.cache_data.clear(); st.rerun()
        st.markdown("</div>", unsafe_allow_html=True)
    st.stop()

# ══════════════════════════════════════════════════════════════════════════════════
#  SIDEBAR MODULE
# ══════════════════════════════════════════════════════════════════════════════════
with st.sidebar:
    st.markdown("## Approvals Team Dashboard")
    if is_admin(): badge_cls, badge_txt = "badge-admin", "ADMIN"
    elif st.session_state.role == "supervisor": badge_cls, badge_txt = "badge-supervisor", "SUPERVISOR"
    else: badge_cls, badge_txt = "badge-expert", "EXPERT"
    safe_curr_dn = html.escape(str(cur_user().get('display_name', '–')))
    st.markdown(f"👤 **{safe_curr_dn}** <span class='badge {badge_cls}'>{badge_txt}</span>", unsafe_allow_html=True)
    
    st.divider()
    c_ui1, c_ui2 = st.columns(2)
    with c_ui1:
        presentation_mode = st.toggle("🖥️ Present", value=False)
    with c_ui2:
        new_dark = st.toggle("🌙 Dark", value=st.session_state.dark_mode)
        if new_dark != st.session_state.dark_mode:
            st.session_state.dark_mode = new_dark
            st.rerun()
    if presentation_mode:
        st.markdown("""
            <style>
            [data-testid="stToolbar"] {visibility: hidden !important;}
            header {background: transparent !important;}
            footer {display: none !important;}
            .block-container {padding-top: 1rem !important; padding-bottom: 1rem !important; max-width: 100% !important;}
            </style>
        """, unsafe_allow_html=True)
        st.success("✨ Presentation Mode Active!\n\n1. Press **F11** on your keyboard for Full Screen.\n2. Click the **< Arrow** above to collapse this sidebar (You can bring it back anytime by clicking the **> Arrow**).\n3. Uncheck this box to exit.")

    st.divider()
    
    raw_dates = pd.to_datetime(df_raw["Request Date"]).dropna()
    if not raw_dates.empty:
        max_date = raw_dates.max().date()
        default_from = max_date.replace(day=1)
        default_to = max_date
    else:
        default_from = pd.Timestamp.today().date().replace(day=1)
        default_to = pd.Timestamp.today().date()
        
    import datetime
    min_d = datetime.date(2025, 1, 1)
    max_d = df_raw["Date Only"].dropna().max() if not df_raw.empty else default_to
    if pd.isna(min_d): min_d = default_from
    if pd.isna(max_d): max_d = default_to

    date_range = st.date_input("Date Range", value=(default_from, default_to), min_value=min_d, max_value=max_d)
    
    if isinstance(date_range, (list, tuple)) and len(date_range) == 2:
        d_from, d_to = date_range
    else:
        d_from, d_to = default_from, default_to
        
    if d_from == d_to: st.caption(f"📅 {DAYS_AR.get(pd.to_datetime(d_from).day_name(), '')}")
        
    delta_days = (d_to - d_from).days + 1
    prev_d_from, prev_d_to = d_from - timedelta(days=delta_days), d_from - timedelta(days=1)
    
    PERIOD_KEY = f"{d_from}_{d_to}"
    
    df_raw = _with_archive(df_raw, prev_d_from, d_to)

    
    sel_hic = st.multiselect("HIC", sorted(df_raw["HIC"].dropna().astype(str).unique()))
    sel_req_type = st.multiselect("Request Type", sorted(df_raw["Request Type"].dropna().astype(str).unique()))
    
    st.markdown("### ⏰ Time Filter")
    # Quick filters
    quick_shift = st.radio("Quick Shift Filter", [
        "All Day (24h)",
        "☕ Morning Shift (7 AM - 3 PM)", 
        "🔥 Evening Shift (3 PM - 11 PM)", 
        "🌙 Night Shift (11 PM - 7 AM)"
    ], index=0)
    
    # Define hour range based on quick shift
    default_range = (0, 23)
    if "Morning" in quick_shift: default_range = (7, 14)
    elif "Evening" in quick_shift: default_range = (15, 22)
    elif "Night" in quick_shift: default_range = (23, 6)
    
    sel_hour_range = st.slider("Select Custom Hour Range", 0, 23, default_range, format="%d:00")
    if sel_hour_range != (0, 23):
        st.caption(f"Filtering from {sel_hour_range[0]}:00 to {sel_hour_range[1]}:59")

    if is_admin():
        st.divider()
        st.markdown("### 🧪 AFR Impact Simulator")
        exclude_afr_window = st.toggle("🚫 Exclude Off-Hours AFR (1AM–10AM)", value=False, help="يستبعد أوقات الرد فقط في الفترة المحددة من حساب الـ AFR والـ SLA مع الإبقاء على عدد التيكتات كما هو.")
        if exclude_afr_window:
            excl_afr_hours = st.slider("Excluded AFR Window", 0, 23, (1, 10), format="%d:00")
            st.caption(f"⏱️ Excluding AFR from {excl_afr_hours[0]}:00 to {excl_afr_hours[1]}:00 (Ticket count unchanged)")
        else:
            excl_afr_hours = (1, 10)
    else:
        exclude_afr_window = False
        excl_afr_hours = (1, 10)


    st.markdown("<br><br>", unsafe_allow_html=True); st.divider()
    if is_admin() and pending_count() > 0: st.warning(f"🔔 {pending_count()} pending requests")
    st.success("📡 Master Live-DB Synced")
    if is_admin() and st.session_state.get("_store_save_err"): st.error("⚠️ آخر حفظ للإعدادات فشل: " + st.session_state["_store_save_err"])
    if is_admin() and st.button("🔄 Refresh Master Tables", use_container_width=True): st.cache_data.clear(); st.rerun()
    if is_admin(): (st.caption if (_sync_status["ok"] and "⚠️" not in _sync_status["msg"]) else st.warning)(f"📅 Working Days sync: {_sync_status['msg']}")

    sb1, sb2 = st.columns(2)
    with sb1:
        if st.button("⚙️ Settings", use_container_width=True): st.session_state.page = "settings"; st.rerun()
    with sb2:
        if st.button("🚪 Logout", use_container_width=True):
            st.query_params.clear()
            for k in ("authenticated", "username", "role", "page", "force_onboard"): st.session_state.pop(k, None)
            st.rerun()


def parse_col_date_header(col_str):
    clean_col = re.sub(r'(?i)\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b', '', str(col_str)).strip()
    match = re.search(r'(\d{1,2}[-/\s]+(?:[A-Za-z]+|\d{1,2})[-/\s]+\d{4}|\d{4}[-/\s]+\d{1,2}[-/\s]+\d{1,2})', clean_col)
    if match:
        try: return pd.to_datetime(match.group(1), dayfirst=True).date()
        except: pass
    try:
        if clean_col.isdigit() and len(clean_col) == 5:
            return pd.to_datetime(float(clean_col), unit="D", origin="1899-12-30").date()
    except: pass
    return None

def parse_sheet_dates(series):
    nums = pd.to_numeric(series, errors='coerce')
    dates_from_nums = pd.to_datetime(nums, unit="D", origin="1899-12-30")
    dates_from_strs = pd.to_datetime(series, errors='coerce')
    return dates_from_nums.fillna(dates_from_strs)

# ══════════════════════════════════════════════════════════════════════════════════
#  DATA FILTERING INFRASTRUCTURE
# ══════════════════════════════════════════════════════════════════════════════════
if not df_raw.empty:
    df = df_raw[(df_raw["Date Only"] >= d_from) & (df_raw["Date Only"] <= d_to)].copy()
    df_prev_all = df_raw[(df_raw["Date Only"] >= prev_d_from) & (df_raw["Date Only"] <= prev_d_to)].copy()

if sel_hic and not df.empty: 
    df = df[df["HIC"].isin(sel_hic)]
    df_prev_all = df_prev_all[df_prev_all["HIC"].isin(sel_hic)]
if sel_req_type and not df.empty: 
    df = df[df["Request Type"].isin(sel_req_type)]
    df_prev_all = df_prev_all[df_prev_all["Request Type"].isin(sel_req_type)]
if not df.empty:
    if "sel_hour_range" in locals():
        start_h, end_h = sel_hour_range
        if start_h <= end_h:
            df = df[(df["Hour"] >= start_h) & (df["Hour"] <= end_h)]
            df_prev_all = df_prev_all[(df_prev_all["Hour"] >= start_h) & (df_prev_all["Hour"] <= end_h)]
        else: # Night shift wrap-around (e.g., 23 to 6)
            df = df[(df["Hour"] >= start_h) | (df["Hour"] <= end_h)]
            df_prev_all = df_prev_all[(df_prev_all["Hour"] >= start_h) | (df_prev_all["Hour"] <= end_h)]

# Preserve raw AFR for Before/After comparison and apply off-hours AFR exclusion mask if toggled
if not df.empty and "Response Take (min)" in df.columns:
    df["_Raw Response Take (min)"] = df["Response Take (min)"].copy()
if not df_prev_all.empty and "Response Take (min)" in df_prev_all.columns:
    df_prev_all["_Raw Response Take (min)"] = df_prev_all["Response Take (min)"].copy()

def _in_excl_window(hour_series, start_h, end_h):
    if start_h < end_h:
        return (hour_series >= start_h) & (hour_series < end_h)
    elif start_h > end_h:
        return (hour_series >= start_h) | (hour_series < end_h)
    return pd.Series(False, index=hour_series.index)

if "exclude_afr_window" in locals() and exclude_afr_window:
    _es, _ee = excl_afr_hours
    if not df.empty and "Response Take (min)" in df.columns:
        df.loc[_in_excl_window(df["Hour"], _es, _ee), "Response Take (min)"] = np.nan
    if not df_prev_all.empty and "Response Take (min)" in df_prev_all.columns:
        df_prev_all.loc[_in_excl_window(df_prev_all["Hour"], _es, _ee), "Response Take (min)"] = np.nan

def get_roster_stats(roster_df, start_date, end_date):
    counts = {exp: {"wd": 0, "off": 0, "ann": 0, "cas": 0, "sick": 0} for exp in OFFICIAL_EXPERTS}
    if roster_df.empty: return counts
    valid_cols = []
    for col in roster_df.columns:
        col_date = parse_col_date_header(col)
        if col_date and start_date <= col_date <= end_date:
            valid_cols.append(col)

    df_r_str = roster_df.astype(str)
    for exp in OFFICIAL_EXPERTS:
        exp_id = EXPERT_ID_MAP.get(exp, "")
        if exp_id:
            mask = df_r_str.apply(lambda row: str(exp_id).strip().lower() in [str(x).strip().lower() for x in row.values], axis=1)
            exp_rows = df_r_str[mask]
            if not exp_rows.empty and valid_cols:
                safe_cols = [c for c in valid_cols if c in exp_rows.columns]
                if safe_cols:
                    vals_lower = [str(v).strip().lower() for v in exp_rows[safe_cols].values.flatten() if str(v).strip().lower() not in ['nan', 'none', '']]
                    
                    wd_count = 0
                    off_count = 0
                    ann_count = 0
                    cas_count = 0
                    sick_count = 0
                    
                    for v in vals_lower:
                        # If it contains numbers (e.g. shift times like "08:00", "4:00", "8"), it's a working day
                        if re.search(r'\d', v):
                            wd_count += 1
                        else:
                            # It's some text meaning they are not working
                            if any(x in v for x in ['sick', 'مرضي', 'مرضى']):
                                sick_count += 1
                            elif v in ('v', 'a') or any(x in v for x in ['annual', 'vacation', 'حج', 'سنوي', 'سنوى']):
                                ann_count += 1
                            elif any(x in v for x in ['casual', 'عارضة', 'عارضه', 'وفاة']):
                                cas_count += 1
                            else:
                                # Default to 'off' for anything else like (off, راحة, غياب, انقطاع, استقالة, etc)
                                off_count += 1
                                
                    counts[exp]["wd"] = wd_count
                    counts[exp]["off"] = off_count
                    counts[exp]["ann"] = ann_count
                    counts[exp]["cas"] = cas_count
                    counts[exp]["sick"] = sick_count
                    
    return counts

curr_roster_counts = get_roster_stats(df_roster, d_from, d_to)
prev_roster_counts = get_roster_stats(df_roster, prev_d_from, prev_d_to)

out_req_dict, prev_out_req_dict = {}, {}
global_jhah, global_support, prev_global_jhah, prev_global_support = 0, 0, 0, 0

if not df_out_req.empty:
    date_col = next((c for c in df_out_req.columns if "date" in c.lower() or "تاريخ" in c or "time" in c.lower() or "يوم" in c), df_out_req.columns[0] if not df_out_req.empty else None)
    source_col = next((c for c in df_out_req.columns if "source" in c.lower() or "مصدر" in c), None)
    expert_col = next((c for c in df_out_req.columns if "expert" in c.lower() or "agent" in c.lower() or "اسم" in c), None)
    
    if date_col:
        df_out_req["Parsed_Date"] = parse_sheet_dates(df_out_req[date_col]).dt.date
        df_out_filtered = df_out_req[(df_out_req["Parsed_Date"] >= d_from) & (df_out_req["Parsed_Date"] <= d_to)].copy()
        
        if source_col: global_jhah = df_out_filtered[df_out_filtered[source_col].astype(str).str.lower().str.contains("jhah", na=False)].shape[0]
        global_support = len(df_out_filtered) - global_jhah
        
        if expert_col:
            df_out_filtered["Norm_Expert"] = df_out_filtered[expert_col].fillna("").astype(str).apply(normalize_expert_name).str.lower()
            for exp_name, grp in df_out_filtered.groupby("Norm_Expert"):
                if not exp_name or exp_name == "nan": continue 
                j_count = grp[grp[source_col].astype(str).str.lower().str.contains("jhah", na=False)].shape[0] if source_col else 0
                out_req_dict[exp_name] = {"JHAH": j_count, "Support Req": len(grp) - j_count}
                
        df_out_prev = df_out_req[(df_out_req["Parsed_Date"] >= prev_d_from) & (df_out_req["Parsed_Date"] <= prev_d_to)].copy()
        if source_col: prev_global_jhah = df_out_prev[df_out_prev[source_col].astype(str).str.lower().str.contains("jhah", na=False)].shape[0]
        prev_global_support = len(df_out_prev) - prev_global_jhah
        
        if expert_col:
            df_out_prev["Norm_Expert"] = df_out_prev[expert_col].fillna("").astype(str).apply(normalize_expert_name).str.lower()
            for exp_name, grp in df_out_prev.groupby("Norm_Expert"):
                if not exp_name or exp_name == "nan": continue 
                j_count = grp[grp[source_col].astype(str).str.lower().str.contains("jhah", na=False)].shape[0] if source_col else 0
                prev_out_req_dict[exp_name] = {"JHAH": j_count, "Support Req": len(grp) - j_count}

expert_quality_deductions, df_q_filtered = {}, pd.DataFrame()
if not df_quality.empty and "Date" in df_quality.columns and "Severity" in df_quality.columns and "Expert Name" in df_quality.columns:
    df_quality['Parsed_Date'] = parse_sheet_dates(df_quality['Date']).dt.date
    df_q_filtered = df_quality[(df_quality['Parsed_Date'] >= d_from) & (df_quality['Parsed_Date'] <= d_to)].copy()
    def get_deduction(sev):
        s = str(sev).strip().lower()
        if s == 'critical': return 5.0
        elif s == 'major': return 2.0
        elif s == 'medium': return 1.0
        elif s == 'minor': return 0.5
        return 0.0
    df_q_filtered['Deduction'] = df_q_filtered['Severity'].apply(get_deduction)
    df_q_filtered['Norm_Expert'] = df_q_filtered['Expert Name'].apply(normalize_expert_name).str.lower()
    df_q_filtered['Display_Expert'] = df_q_filtered['Expert Name'].apply(normalize_expert_name)
    expert_quality_deductions = df_q_filtered.groupby('Norm_Expert')['Deduction'].sum().to_dict()

# ── تقسيم البونص لـ جودة وإنتاجية ──
expert_bonus_qty, expert_bonus_qual = {}, {}
df_b_filtered = pd.DataFrame()
if 'df_bonus_raw' in globals() and not df_bonus_raw.empty and "Date" in df_bonus_raw.columns:
    df_bonus_raw['Parsed_Date'] = parse_sheet_dates(df_bonus_raw['Date']).dt.date
    df_b_filtered = df_bonus_raw[(df_bonus_raw['Parsed_Date'] >= d_from) & (df_bonus_raw['Parsed_Date'] <= d_to)].copy()
    
    if not df_b_filtered.empty:
        if "Bouns Score" in df_b_filtered.columns: df_b_filtered.rename(columns={"Bouns Score": "Bonus Score"}, inplace=True)
        df_b_filtered['Bonus Score'] = pd.to_numeric(df_b_filtered['Bonus Score'], errors='coerce').fillna(0)
        df_b_filtered['Norm_Expert'] = df_b_filtered['Agent_Name'].astype(str).apply(normalize_expert_name).str.lower()
        
        if 'Bonus Category' not in df_b_filtered.columns: df_b_filtered['Bonus Category'] = 'Quantity'
        
        qual_mask = df_b_filtered['Bonus Category'].astype(str).str.lower().str.contains('quality|جودة|كواليت', na=False)
        
        expert_bonus_qty = df_b_filtered[~qual_mask].groupby('Norm_Expert')['Bonus Score'].sum().to_dict()
        expert_bonus_qual = df_b_filtered[qual_mask].groupby('Norm_Expert')['Bonus Score'].sum().to_dict()


def _get_expert_photo(agent_name):
    default_av = "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
    norm_target = normalize_expert_name(agent_name).lower()
    for u in st.session_state.db_users.values():
        u_an = normalize_expert_name(u.get("agent_name") or "").lower()
        u_dn = normalize_expert_name(u.get("display_name") or "").lower()
        if norm_target in (u_an, u_dn) and u.get("photo"):
            return u.get("photo")
    return default_av



# ══════════════════════════════════════════════════════════════════════════════════
#  SETTINGS / ADMIN CONTROL SINK
# ══════════════════════════════════════════════════════════════════════════════════
if st.session_state.page == "settings":
    if st.button("← Back to Dashboard"): st.session_state.page = "dashboard"; st.rerun()
    urow = st.session_state.db_users.get(me(), {})

    if is_admin():
        st.markdown("## ⚙️ Admin Control Panel")
        atab1, atab2, atab3, atab4 = st.tabs(["👤 My Profile", "🔔 Requests Queue", "👥 Manage System Accounts", "📜 Access Logs"])

        with atab1:
            st.markdown("<div class='section-card'>", unsafe_allow_html=True)
            with st.form("admin_profile_edit"):
                st.subheader("📋 Edit Profile")
                p_grad = st.text_input("🎓 Graduation Year", value=urow.get("grad_year", ""))
                p_bio = st.text_input("✍️ Bio / Quote", value=urow.get("bio", ""))
                p_email = st.text_input("📧 Your Email Address", value=urow.get("personal_email", ""))
                if st.form_submit_button("💾 Save Data", use_container_width=True):
                    urow["grad_year"] = p_grad; urow["bio"] = p_bio; urow["personal_email"] = p_email
                    update_sheet_profile(me(), urow)
                    st.success("✅ Profile updated successfully!"); time.sleep(1); st.cache_data.clear(); st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

        with atab2:
            st.markdown("### 🔔 Pending Access Requests")
            pending = [r for r in requests_list() if r["status"] == "pending"]
            if not pending: st.info("✅ No pending requests at the moment.")
            else:
                for req in pending:
                    if req["type"] == "new_account":
                        p_data = json.loads(req["new_value"])
                        safe_name, safe_id = html.escape(str(p_data.get('name'))), html.escape(str(p_data.get('id')))
                        st.markdown(f"<div class='req-pending'>🕐 <b>{req['ts']}</b> &nbsp;|&nbsp; 🆕 New account request for: <b>{safe_name}</b> (ID: {safe_id})</div>", unsafe_allow_html=True)
                        rc1, rc2 = st.columns(2)
                        with rc1:
                            if st.button("✅ Approve", key=f"apr_na_{req['id']}", use_container_width=True):
                                add_user_to_sheet(p_data['id'], p_data['id'], "expert", p_data['name'], p_data['name'])
                                req["status"] = "approved"; _save_store()
                                send_approval_email(p_data['email'], p_data['name'], p_data['id'], cur_user().get("display_name", "Team Leader"))
                                st.success("Approved!"); time.sleep(1); st.cache_data.clear(); st.rerun()
                        with rc2:
                            if st.button("❌ Deny", key=f"rej_na_{req['id']}", use_container_width=True):
                                reject_request(req["id"])
                                st.warning("Rejected!"); time.sleep(1); st.rerun()

        with atab3:
            st.markdown("### 👥 Current Employee Management (Live on Sheet)")
            for uname, u_data in list(st.session_state.db_users.items()):
                with st.expander(f"👤 {u_data['display_name']} (@{uname}) — [{u_data['role'].upper()}]"):
                    with st.form(f"f_edit_{uname}"):
                        eu_dn = st.text_input("Display Name", value=u_data["display_name"])
                        eu_role = st.selectbox("Role", ["expert", "supervisor", "admin"], index=["expert", "supervisor", "admin"].index(u_data["role"]) if u_data["role"] in ["expert", "supervisor", "admin"] else 0)
                        eu_an = st.text_input("Agent Key Mapping", value=u_data["agent_name"] or "")
                        c_sav, c_del = st.columns([3, 1])
                        with c_sav: saved = st.form_submit_button("💾 Update Account", use_container_width=True)
                        with c_del: deleted = st.form_submit_button("🗑️ Delete Employee", use_container_width=True)
                    if saved:
                        update_user_role_dname_aname_sheet(uname, eu_role, eu_dn, eu_an)
                        st.success("Updated!"); time.sleep(1); st.cache_data.clear(); st.rerun()
                    if deleted:
                        if uname == "admin": st.error("Cannot delete the primary admin account!")
                        else:
                            delete_user_from_sheet(uname)
                            st.success("Deleted completely from Google Sheets!"); time.sleep(1); st.cache_data.clear(); st.rerun()
                    st.markdown("---")
                    ph_c1, ph_c2 = st.columns([1, 3])
                    with ph_c1:
                        _cur_ph = u_data.get("photo", "") or "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
                        st.markdown(f'<img src="{html.escape(_cur_ph)}" referrerpolicy="no-referrer" style="width:76px; height:76px; border-radius:50%; object-fit:cover; object-position:top; border:2px solid #2563eb;">', unsafe_allow_html=True)
                    with ph_c2:
                        up_ph = st.file_uploader("📷 Upload Profile Photo (JPG / PNG)", type=["jpg", "jpeg", "png", "webp"], key=f"up_ph_{uname}")
                        if up_ph is not None:
                            if st.button("💾 Save Photo to Sheet", key=f"btn_ph_{uname}", use_container_width=True):
                                b64_uri = encode_profile_photo_b64(up_ph)
                                if update_sheet_user_photo(uname, b64_uri):
                                    st.success("✅ Photo uploaded & saved!"); time.sleep(1); st.cache_data.clear(); st.rerun()

        with atab4:
            st.markdown("### 📜 System Access Logs")
            logs = st.session_state.store.get("login_logs", [])
            if not logs: st.info("✅ No login records found.")
            else:
                df_logs = pd.DataFrame(logs)[::-1].reset_index(drop=True)
                st.dataframe(df_logs, use_container_width=True)
                if st.button("🗑️ Clear Logs", use_container_width=True):
                    st.session_state.store["login_logs"] = []
                    _save_store()
                    st.success("Logs cleared successfully!"); time.sleep(1); st.rerun()
    else:
        with st.form("exp_profile_edit"):
            st.subheader("📋 Edit Profile")
            p_grad = st.text_input("🎓 Graduation Year", value=urow.get("grad_year", ""))
            p_bio = st.text_input("✍️ Bio / Quote", value=urow.get("bio", ""))
            p_email = st.text_input("📧 Your Email Address", value=urow.get("personal_email", ""))
            if st.form_submit_button("💾 Save", use_container_width=True):
                urow["grad_year"] = p_grad; urow["bio"] = p_bio; urow["personal_email"] = p_email
                update_sheet_profile(me(), urow)
                st.success("Saved!"); time.sleep(1); st.cache_data.clear(); st.rerun()
    st.stop()

# ══════════════════════════════════════════════════════════════════════════════════
#  MASTER PPTX GENERATOR FUNCTION
# ══════════════════════════════════════════════════════════════════════════════════
def generate_pptx_summary(d_from_str, d_to_str, total_val, avg_per_day_val, ok_val, ok_pct_val, issue_val, issue_pct_val, afr_str, tat_str, stores_val, actions_val, jhah_val, support_val, req_counts_dict, req_pct_dict, hic_df, hrs_df, daily_vol_df, sc_g):
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
        from pptx.enum.text import PP_ALIGN
        from pptx.dml.color import RGBColor
        from io import BytesIO

        prs = Presentation()

        slide_title = prs.slides.add_slide(prs.slide_layouts[0])
        slide_title.shapes.title.text = "In-Store Requests: Operational Summary Presentation"
        slide_title.placeholders[1].text = f"Performance Period: {d_from_str} to {d_to_str}\nAlDawaa Approvals Team Executive Board Review"

        slide_kpi = prs.slides.add_slide(prs.slide_layouts[5])
        slide_kpi.shapes.title.text = "1. Operational Excellence & Throughput KPIs"
        table_shape = slide_kpi.shapes.add_table(6, 4, Inches(0.5), Inches(1.5), Inches(9), Inches(3.2)).table
        for i in range(4):
            table_shape.cell(0, i).text = "Metric Descriptor" if i % 2 == 0 else "System Value"
            table_shape.cell(0, i).fill.solid(); table_shape.cell(0, i).fill.fore_color.rgb = RGBColor(37, 99, 235)
            table_shape.cell(0, i).text_frame.paragraphs[0].font.color.rgb = RGBColor(255, 255, 255)
            table_shape.cell(0, i).text_frame.paragraphs[0].font.bold = True
        metrics = [
            ("Tickets Count", f"{total_val:,}"), ("Total Actions", f"{actions_val:,}"),
            ("Closed Completed", f"{ok_val:,} ({ok_pct_val:.1f}%)"), ("Closed with Issue", f"{issue_val:,} ({issue_pct_val:.1f}%)"),
            ("AFR (Avg Response)", afr_str), ("TAT (Avg Service Time)", tat_str),
            ("Stores Served", f"{stores_val:,}"), ("Avg Requests / Day", f"{avg_per_day_val:.1f}"),
            ("JHAH Out Volumes", f"{jhah_val:,}"), ("Support Out Volumes", f"{support_val:,}")
        ]
        r, c = 1, 0
        for m_name, m_val in metrics:
            table_shape.cell(r, c).text = m_name
            table_shape.cell(r, c+1).text = str(m_val)
            table_shape.cell(r, c+1).text_frame.paragraphs[0].font.bold = True
            c += 2
            if c >= 4: c, r = 0, r + 1

        slide_rt = prs.slides.add_slide(prs.slide_layouts[5])
        slide_rt.shapes.title.text = "2. Service Resolution Speed (TAT) by Request Type"
        rows_rt = min(9, len(req_counts_dict) + 1)
        table_rt = slide_rt.shapes.add_table(rows_rt, 3, Inches(0.5), Inches(1.5), Inches(9), Inches(rows_rt * 0.45)).table
        headers_rt = ["Request Category Type", "Handled Volume Shares", "Percentage Split (%)"]
        for idx, text in enumerate(headers_rt):
            table_rt.cell(0, idx).text = text
            table_rt.cell(0, idx).fill.solid(); table_rt.cell(0, idx).fill.fore_color.rgb = RGBColor(15, 23, 42)
            table_rt.cell(0, idx).text_frame.paragraphs[0].font.color.rgb = RGBColor(255, 255, 255)
        for r_idx, (rt_name, rt_count) in enumerate(list(req_counts_dict.items())[:8]):
            table_rt.cell(r_idx + 1, 0).text = str(rt_name)
            table_rt.cell(r_idx + 1, 1).text = f"{rt_count:,} tickets"
            table_rt.cell(r_idx + 1, 2).text = f"{req_pct_dict.get(rt_name, 0)}%"

        slide_hic = prs.slides.add_slide(prs.slide_layouts[5])
        slide_hic.shapes.title.text = "3. Health Insurance Providers (HIC) Shares"
        if not hic_df.empty:
            rows_hic = min(7, len(hic_df) + 1)
            table_hic = slide_hic.shapes.add_table(rows_hic, 2, Inches(0.5), Inches(1.5), Inches(9), Inches(rows_hic * 0.5)).table
            table_hic.cell(0, 0).text = "Insurance Provider"; table_hic.cell(0, 1).text = "Resolved Tickets Volume"
            for i in range(2): 
                table_hic.cell(0, i).fill.solid(); table_hic.cell(0, i).fill.fore_color.rgb = RGBColor(13, 148, 136)
                table_hic.cell(0, i).text_frame.paragraphs[0].font.color.rgb = RGBColor(255, 255, 255)
            for r_idx, row in hic_df.head(6).reset_index(drop=True).iterrows():
                table_hic.cell(r_idx + 1, 0).text = str(row.get("HIC", "Unknown"))
                table_hic.cell(r_idx + 1, 1).text = f"{int(row.get('Volume', 0)):,} tickets"

        slide_hr = prs.slides.add_slide(prs.slide_layouts[5])
        slide_hr.shapes.title.text = "4. Hourly Traffic Curves & Response Flow Rate"
        if not hrs_df.empty:
            peak_row = hrs_df.loc[hrs_df['Volume'].idxmax()]
            tx = slide_hr.shapes.add_textbox(Inches(0.5), Inches(1.5), Inches(9), Inches(4)).text_frame
            tx.add_paragraph().text = f"• Total Operational Workload Curves tracked over full 24-Hour cycles."
            tx.add_paragraph().text = f"• Busiest Hourly Traffic Peak discovered at: {peak_row.name if hasattr(peak_row, 'name') else 'Peak hour'} with a massive surge volume."
            tx.add_paragraph().text = f"• Average Response Speed (FRT) during hourly shifts: {hrs_df['AR'].mean():.1f} minutes."
            tx.add_paragraph().text = f"• Systemic Bottlenecks are mitigated via the updated Overlapping Schedule Matrix."
            for p in tx.paragraphs: p.font.size = Pt(16)

        slide_wl = prs.slides.add_slide(prs.slide_layouts[5])
        slide_wl.shapes.title.text = "5. Daily Workload & Resource Capacity Efficiency"
        if not daily_vol_df.empty:
            tx = slide_wl.shapes.add_textbox(Inches(0.5), Inches(1.5), Inches(9), Inches(4)).text_frame
            tx.add_paragraph().text = f"• Average Workload Ratio across selected cycle: {daily_vol_df['Tickets per Agent'].mean():.1f} tickets per Expert daily."
            tx.add_paragraph().text = f"• Maximum surge Workload tracked at: {daily_vol_df['Tickets per Agent'].max():.1f} requests/agent."
            tx.add_paragraph().text = f"• Agent Schedule Status: Linked directly to 'Working Days' Live Roster Matrix."
            for p in tx.paragraphs: p.font.size = Pt(16)

        slide_team = prs.slides.add_slide(prs.slide_layouts[5])
        slide_team.shapes.title.text = "6. Team Performance Leaderboard Scorecard Matrix"
        if not sc_g.empty:
            cols_to_show = ["Rank", "Expert", "Tickets Count", "Emails Count", "Cases/Day", "Bonus Score", "% Achievement from Target", "Service Quality"]
            rows = len(sc_g) + 1
            table_team = slide_team.shapes.add_table(rows, 8, Inches(0.5), Inches(1.5), Inches(9), Inches(rows * 0.45)).table
            for c_idx, col_name in enumerate(cols_to_show):
                table_team.cell(0, c_idx).text = str(col_name).replace('% Achievement from Target', 'Target %').replace('Tickets Count', 'Tickets').replace('Emails Count', 'Emails')
                table_team.cell(0, c_idx).fill.solid(); table_team.cell(0, c_idx).fill.fore_color.rgb = RGBColor(15, 23, 42)
                table_team.cell(0, c_idx).text_frame.paragraphs[0].font.color.rgb = RGBColor(255, 255, 255)
                table_team.cell(0, c_idx).text_frame.paragraphs[0].font.bold = True
            for r_idx, row in sc_g.reset_index(drop=True).iterrows():
                for c_idx, col_name in enumerate(cols_to_show):
                    table_team.cell(r_idx + 1, c_idx).text = str(row.get(col_name, ""))
                    table_team.cell(r_idx + 1, c_idx).text_frame.paragraphs[0].font.size = Pt(11)

        ppt_stream = BytesIO()
        prs.save(ppt_stream)
        ppt_stream.seek(0)
        return ppt_stream, None
    except Exception as e:
        return None, f"An error occurred while generating presentation: {str(e)}"

# ══════════════════════════════════════════════════════════════════════════════════
#  DASHBOARD MAIN MODULE
# ══════════════════════════════════════════════════════════════════════════════════
run_overrides = _load_store().get("overrides", {})
global_settings = run_overrides.get("GLOBAL_SETTINGS", {})
global_target = float(global_settings.get("GLOBAL_TARGET", 0))
global_sla_afr = float(global_settings.get("SLA_AFR", 15.0))
global_resp_target = float(global_settings.get("RESP_TARGET", 50.0))
global_ach_gate = float(global_settings.get("ACH_GATE", 90.0))   # min achievement % to enter Top 4 (0 = off)
global_rank_mode = str(global_settings.get("RANK_MODE", "weighted"))

def _build_support_message(kind, name, d_from, d_to, afr=None, cpd=None, closing="", strength=None, follow_up="آخر الأسبوع"):
    """Professional, strengths-first coaching emails: appreciation -> one focus -> concrete plan -> leader's role -> follow-up."""
    per = f"({d_from} إلى {d_to})"
    def _num(x):
        try: return float(str(x).replace(",", ""))
        except Exception: return None
    afr_txt = f" (متوسطك الحالي {afr})" if afr and afr != "00:00:00" else ""
    c = _num(cpd)
    cpd_txt = f" (حالياً {c:g} حالة في اليوم)" if c else ""
    tgt_txt = f"، مثلاً نوصل لـ {round(c * 1.1, 1):g} حالة في اليوم" if c else ""
    hi = f"أهلاً يا {name}،\n\n"
    bye = f"\n\n{closing}" if closing else ""
    strength_line = (f"أكتر حاجة بتميّزك في الفترة {per} هي {strength}، وده واضح وبيتقدّر."
                     if strength else "شايف التزامك ومجهودك المستمر، وده بيتقدّر وأساس نبني عليه.")

    def _compose(intro, focus_title, focus_text, actions, my_role=None):
        secs = [
            "✅ اللي شغال كويس\n" + strength_line,
            f"🎯 نقطة التركيز: {focus_title}\n{focus_text}",
            "🛠️ خطتنا\n" + "\n".join("• " + x for x in actions),
            "🤝 دوري أنا\n" + (my_role or "أشيل أي عقبة في إيدي، وأديك أولوية في الدعم والتوضيح، وأتابع معاك بشكل خفيف من غير ضغط."),
            f"📅 المتابعة\nهنقعد سوا {follow_up} نشوف التقدّم ونعدّل الخطة لو احتجنا، ونحتفل بأي خطوة للقدام حتى لو صغيرة.",
        ]
        return hi + intro + "\n\n" + "\n\n".join(secs) + bye

    if "تقدير التحسن" in kind:
        return (f"🙌 لاحظت تقدّمك يا {name}",
                hi + f"حبيت أقولك بنفسي: لاحظت التحسّن في شغلك مؤخراً {per}، وده مش بييجي صدفة. بييجي من اجتهاد وصبر، وده بالظبط اللي بيبني خبير قوي.\n\n"
                "✅ اللي لفت نظري\n" + strength_line + "\n\n"
                "🎯 الخطوة الجاية\nنحافظ على الزخم ده، ونختار بند واحد كمان نرفعه بنفس الأسلوب اللي نجح معاك.\n\n"
                "🤝 دوري أنا\nأفضل جنبك وأدّيك أي دعم محتاجه عشان تكمّل طالع." + bye)
    if "تحدي الأسبوع" in kind:
        return (f"🔥 تحدي الأسبوع يا {name}",
                hi + "عندي ليك تحدي ودّي الأسبوع الجاي، هدفه نبني سوا مش نقيّم.\n\n"
                "✅ نقطة الانطلاق\n" + strength_line + "\n\n"
                "🔥 التحدي\nاختار بند واحد بس تحسّنه بشكل ملحوظ (سرعة الرد، أو الجودة، أو عدد الحالات)، وحط لنفسك هدف رقمي بسيط وواقعي، وابعتهولي قبل ما نبدأ.\n\n"
                "🛠️ ازاي نكسبه\n• ركّز على البند ده بس، وسيب الباقي على مستواه الحالي.\n• راجع نفسك دقيقتين في نص اليوم وآخره.\n• لو وقفت قدامك أي عقبة، قولي في نفس اليوم.\n\n"
                f"📅 المتابعة\nهنقعد سوا {follow_up} نشوف النتيجة، وهشاركك رأيي بصراحة وتقدير." + bye)
    if "كلمة وجهاً لوجه" in kind:
        return (f"☕ جلسة تطوير سريعة يا {name}؟",
                hi + "حابب نعمل جلسة تطوير سريعة، عشر دقايق بس، نتكلم فيها عن شغلك وطموحك. مش جلسة تقييم.\n\n"
                "🎯 هنتكلم في\n• إيه اللي شغال معاك كويس ونكمّل عليه؟\n• إيه اللي بياخد منك مجهود أكتر من اللازم؟\n• إيه المهارة اللي نفسك تتطوّر فيها؟\n\n"
                "🤝 دوري أنا\nأسمع، وأطلع من الجلسة بخطوتين عمليتين نبدأ بيهم.\n\n"
                "قولي الوقت اللي يناسبك الأسبوع ده، وأنا هظبط وقتي على وقتك." + bye)
    if "بداية جديدة" in kind:
        return (f"🌅 بداية جديدة بخطة واضحة يا {name}",
                _compose(f"كل فترة شغل بتعلّمنا حاجة، والفترة اللي فاتت {per} علّمتنا فين نركّز. دي معلومة مفيدة نبني عليها، مش حكم عليك.",
                         "بند واحد نركّز عليه",
                         "هدفنا بسيط وواضح: نختار بند واحد بس نرفعه الأسبوع ده، ونقيس تقدّمه بنهايته. مش مطلوب قفزة، المطلوب اتجاه صح.",
                         ["نختار البند سوا في أول الأسبوع.", "هدف يومي صغير وواقعي نمشي عليه.", "أي عقبة تقابلك تتقال في نفس اليوم مش آخر الأسبوع."]))
    if "سرعة الرد" in kind:
        return (f"⏱️ نرفع سرعة الرد سوا يا {name}",
                _compose("سرعة الرد من أكتر الحاجات اللي الفروع بتحسها، وهي مهارة بتتبني بالتدريب مش بالضغط، وأنا شايف إنك قادر عليها.",
                         f"سرعة أول رد{afr_txt}",
                         "الهدف نرفع نسبة الحالات اللي بتتردّ خلال وقت الـ SLA بشكل تدريجي، من غير ما نضحّي بالجودة.",
                         ["ابدأ يومك بأقدم تيكت مستني.", "ابعت رد أولي مختصر للفرع حتى لو الحل هياخد وقت.",
                          "لو التيكت محتاج وقت، سيبه بحالة واضحة واتحرك للي بعده.", "وقت الزحمة رتّب الأولويات: الأقدم والأكتر إلحاحاً الأول."]))
    if "الجودة والدقة" in kind:
        return (f"🔍 نبني الجودة سوا يا {name}",
                _compose("الجودة هي اللي بتحمي المريض والفرع، وبتحمي تعبك إنت كمان، لأن الحالة اللي تتقفل صح مبترجعش تاني.",
                         "الدقة قبل الإقفال",
                         "هنراجع الملاحظات سوا بهدوء، ونفهم الأسباب بدل ما نركّز على الأخطاء نفسها.",
                         ["قايمة مراجعة صغيرة من 3 نقاط قبل إقفال أي حالة (بيانات الشركة، رقم الموافقة، الإجراء).",
                          "لو في نقطة مش واضحة في الإجراء، نشرحها سوا في جلسة قصيرة.",
                          "نراجع كام حالة سوا الأسبوع ده كتمرين، مش تقييم."]))
    if "رفع الإنتاجية" in kind:
        return (f"📈 خطوة بخطوة لرفع الإنتاجية يا {name}",
                _compose("الإنتاجية مش مجرد عدد، هي إننا نعمل أكتر بنفس المجهود بشكل أذكى، وأنا مؤمن إن عندك مساحة تكبر فيها.",
                         f"رفع معدل الحالات اليومي{cpd_txt}",
                         f"الهدف زيادة تدريجية وواقعية{tgt_txt}.",
                         ["نحدد نوع الحالات اللي بياخد أكتر وقت منك، ونلاقي له طريقة أسرع أو قالب جاهز.",
                          "ننظّم اليوم: التيكتات السريعة الأول، والمعقدة في وقت مخصص ليها.",
                          "نتابع الرقم كل يوم مش آخر الأسبوع، عشان نعدّل بدري."]))
    if "المتابعة والتصعيد" in kind:
        return (f"📧 قوّة التوثيق مع شركات التأمين يا {name}",
                _compose("المتابعة والتصعيد بالإيميل مع شركات التأمين من أهم أدوات التوثيق عندنا، بيحمي حق الفرع وبيثبت مجهودنا.",
                         "التصعيد في الوقت المناسب",
                         "الهدف إن كل حالة اتأخرت أو الشركة ماردّتش عليها تتصعّد بإيميل موثّق.",
                         ["نحدد سوا متى التصعيد مناسب (تأخير في الرد، رفض غير مبرر، نقص مستندات).",
                          "نجهّز قالب إيميل جاهز يوفّر وقتك.",
                          "نراجع مثال حقيقي سوا عشان الصورة تكون واضحة."]))
    # default: general build plan
    return (f"🏗️ خطتنا للأسبوع الجاي يا {name}",
            _compose("حبيت أقعد معاك على خطة بسيطة نبني بيها الأسبوع الجاي، مش لتقييم، لكن لأني شايف إن عندك مساحة نمو حقيقية.",
                     "بند واحد بس",
                     "بدل ما نشتغل على كل حاجة مرة واحدة، نختار بند واحد نرفعه الأسبوع ده. بند واحد بيتحسّن بجد أحسن من خمسة بنجري وراهم.",
                     ["نحدد هدف يومي واضح ومعقول نمشي عليه.", "تراجع نفسك في نص اليوم وآخره، دقيقتين بس.", "أي عقبة تقابلك تقولي عليها في نفس اليوم."]))


def _render_score_table_html(parts):
    """Compact styled HTML table: each metric = points (colored) + the % it came from."""
    rc = next(c for c in parts.columns if c.startswith("Response %"))
    metrics = [("Quality /35", "Quality %", 35.0), ("Count /30", "Achievement %", 30.0),
               ("Response /20", rc, 20.0), ("Escalation /15", "Escalation %", 15.0)]
    def _clr(v, mx):
        r = v / mx
        return "#16a34a" if r >= 0.9 else ("#d97706" if r >= 0.7 else "#dc2626")
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    head = ("<tr><th style='text-align:left'>Expert</th><th>Quality<br>/35</th><th>Count<br>/30</th>"
            "<th>Bonus<br>/10</th><th>Response<br>/20</th><th>Escalation<br>/15</th><th>Score</th></tr>")
    body = []
    for _, r in parts.iterrows():
        rk = int(r["#"])
        tag = medals.get(rk, f"{rk}.")
        _ga = float(str(r["Achievement %"]).rstrip("%"))
        _warn = " <span title='تحت حد الإنجاز للتوب 4' style='font-size:0.85em'>⚠️</span>" if (global_ach_gate > 0 and _ga < global_ach_gate) else ""
        cells = ["<td>" + tag + " " + html.escape(str(r["Expert"])) + _warn + "</td>"]
        def _mcell(pc, qc, mx):
            v = float(r[pc])
            return ("<td><b style='color:" + _clr(v, mx) + "'>" + f"{v:.1f}" + "</b><br>"
                    "<span style='font-size:0.8em; opacity:0.7'>" + str(r[qc]) + "</span></td>")
        b = float(r["Bonus /10"])
        bonus_cell = ("<td><b style='color:#16a34a'>+" + f"{b:.1f}" + "</b></td>") if b > 0 else "<td><span style='opacity:0.4'>—</span></td>"
        cells.append(_mcell(*metrics[0]))      # Quality
        cells.append(_mcell(*metrics[1]))      # Count
        cells.append(bonus_cell)               # Bonus
        cells.append(_mcell(*metrics[2]))      # Response
        cells.append(_mcell(*metrics[3]))      # Escalation
        sv = float(r["Score"])
        cells.append("<td><b>" + f"{sv:.1f}" + "</b><div style='height:5px; border-radius:3px; "
                     "background:rgba(100,116,139,0.25); margin-top:4px;'><div style='width:"
                     + f"{min(100.0, sv):.0f}" + "%; height:100%; border-radius:3px; background:#2563eb;'></div></div></td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    return "<div class='scorecard-container'><table><thead>" + head + "</thead><tbody>" + "".join(body) + "</tbody></table></div>"


def apply_new_rank(sc_in, df_src):
    """Rank = Quality 35 + Count 30 (+10 bonus, 1 pt per 5% above target, quality>=97)
    + Response 20 (share answered within SLA, vs a target set in Manual Overrides) + Escalation 15."""
    if sc_in.empty or df_src is None or df_src.empty or "Response Take (min)" not in df_src.columns:
        return sc_in, pd.DataFrame()
    s = sc_in.copy()
    qual = s["Service Quality"].astype(str).str.rstrip("%").astype(float)
    ach = s["% Achievement from Target"].astype(str).str.rstrip("%").astype(float)
    tix = pd.to_numeric(s["Tickets Count"], errors="coerce").replace(0, np.nan)
    esc = (pd.to_numeric(s["Emails Count"], errors="coerce") / tix).fillna(0)
    d = df_src.dropna(subset=["Response Take (min)"])
    in_sla = (d["Response Take (min)"] <= global_sla_afr).groupby(d["Assigned By"]).mean()
    resp = s["Expert"].map(in_sla).fillna(0)
    team_esc = pd.to_numeric(s["Emails Count"], errors="coerce").sum() / max(pd.to_numeric(s["Tickets Count"], errors="coerce").sum(), 1)
    parts = pd.DataFrame({
        "Quality /35": (35 - (100 - qual)).clip(0, 35),
        "Count /30": ach.clip(0, 100) * 0.30,
        "Bonus /10": ((ach - 100) / 5).clip(0, 10).where(qual >= 97, 0),
        "Response /20": (resp / (global_resp_target / 100.0)).clip(0, 1) * 20,
        "Escalation /15": (esc / max(team_esc, 1e-9)).clip(0, 1) * 15,
    }, index=s.index)
    parts["Score"] = parts.sum(axis=1).round(1)
    order = list(parts["Score"].sort_values(ascending=False, kind="mergesort").index)
    if global_ach_gate > 0:
        _top = [i for i in order if ach[i] >= global_ach_gate][:4]
        if len(_top) < 4:   # not enough qualified experts -> fill with the best remaining scores
            _top += [i for i in order if i not in _top][:4 - len(_top)]
        order = _top + [i for i in order if i not in _top]
    s, parts = s.loc[order].copy(), parts.loc[order].round(1)
    s["Rank"] = [str(i) for i in range(1, len(s) + 1)]
    s["Rank Score"] = parts["Score"].map("{:.1f}".format)
    _rc = f"Response % (≤{int(global_sla_afr)}m)"
    pct = pd.DataFrame({
        "Quality %": qual, "Achievement %": ach,
        _rc: resp * 100.0, "Escalation %": esc * 100.0,
    }, index=s.index).loc[order].round(1)
    for c in pct.columns:
        pct[c] = pct[c].map(lambda v: f"{v:.1f}%")
    parts = parts.join(pct)
    parts.insert(0, "Expert", s["Expert"])
    parts.insert(0, "#", range(1, len(parts) + 1))
    parts = parts[["#", "Expert", "Quality %", "Quality /35", "Achievement %", "Count /30", "Bonus /10",
                   _rc, "Response /20", "Escalation %", "Escalation /15", "Score"]]
    return s, parts


def resolve_effective_target(d_start, d_end, overrides_store, fallback_global_target):
    """Resolves daily target across [d_start, d_end] using saved period targets if present,
    falling back to GLOBAL_TARGET. Returns (weighted_target, has_explicit_target, coverage_pct, source_desc)."""
    s_dt = pd.to_datetime(d_start).date()
    e_dt = pd.to_datetime(d_end).date()
    total_days = max(1, (e_dt - s_dt).days + 1)

    period_entries = []
    raw_pt = overrides_store.get("period_targets")
    if isinstance(raw_pt, list):
        for item in raw_pt:
            try:
                f_d = pd.to_datetime(item.get("from")).date()
                t_d = pd.to_datetime(item.get("to")).date()
                tg = float(item.get("target", 0))
                if tg > 0 and f_d <= t_d:
                    period_entries.append((f_d, t_d, tg))
            except Exception:
                continue
    elif isinstance(raw_pt, dict):
        for k, v in raw_pt.items():
            try:
                parts = str(k).split("_")
                if len(parts) == 2:
                    f_d = pd.to_datetime(parts[0]).date()
                    t_d = pd.to_datetime(parts[1]).date()
                    tg = float(v)
                    if tg > 0 and f_d <= t_d:
                        period_entries.append((f_d, t_d, tg))
            except Exception:
                continue

    # Also check top-level PERIOD_KEY entries in overrides_store ("YYYY-MM-DD_YYYY-MM-DD": {...})
    for k, v in overrides_store.items():
        if isinstance(v, dict) and "_" in str(k) and k not in ("GLOBAL_SETTINGS", "daily_adjustments", "period_targets"):
            parts = str(k).split("_")
            if len(parts) == 2:
                try:
                    f_d = pd.to_datetime(parts[0]).date()
                    t_d = pd.to_datetime(parts[1]).date()
                    tg_raw = v.get("daily_target", v.get("target", v.get("GLOBAL_TARGET", 0)))
                    tg = float(tg_raw or 0)
                    if tg > 0 and f_d <= t_d:
                        period_entries.append((f_d, t_d, tg))
                except Exception:
                    continue

    if period_entries:
        period_entries.sort(key=lambda x: ((x[1] - x[0]).days, -x[2]))
        day_targets = []
        covered_days = 0
        cur_d = s_dt
        while cur_d <= e_dt:
            matched_tg = None
            for f_d, t_d, tg in period_entries:
                if f_d <= cur_d <= t_d:
                    matched_tg = tg
                    break
            if matched_tg is not None:
                day_targets.append(matched_tg)
                covered_days += 1
            elif fallback_global_target and fallback_global_target > 0:
                day_targets.append(float(fallback_global_target))
            cur_d += timedelta(days=1)

        if day_targets:
            eff_t = float(np.mean(day_targets))
            cov_pct = (covered_days / total_days) * 100.0
            return eff_t, True, cov_pct, f"Period Targets ({cov_pct:.0f}% days covered)"

    if fallback_global_target and float(fallback_global_target) > 0:
        return float(fallback_global_target), True, 100.0, f"Global Target ({float(fallback_global_target):.1f}/day)"

    return 0.0, False, 0.0, "Auto Team Average (Daily Target = 0)"

effective_target, has_explicit_target, target_cov_pct, target_source_desc = resolve_effective_target(
    d_from, d_to, run_overrides, global_target
)


def compute_period_avg_metrics(df_tickets, df_q_all, df_b_all, roster_df, out_req_df, overrides_store, d_start, d_end, target_val):
    """Returns ({exp_lower: qual_val}, {exp_lower: ach_val}, {exp_lower: inc_val}, is_multi_month)."""
    s_dt = pd.to_datetime(d_start).date()
    e_dt = pd.to_datetime(d_end).date()
    # Build month buckets (YYYY-MM) covered by [s_dt, e_dt]
    month_buckets = []
    cur_m = s_dt.replace(day=1)
    while cur_m <= e_dt:
        m_start = max(s_dt, cur_m)
        if cur_m.month == 12:
            next_m = cur_m.replace(year=cur_m.year + 1, month=1, day=1)
        else:
            next_m = cur_m.replace(month=cur_m.month + 1, day=1)
        m_end = min(e_dt, next_m - timedelta(days=1))
        if m_start <= m_end:
            month_buckets.append((m_start, m_end, f"{m_start.year:04d}-{m_start.month:02d}"))
        cur_m = next_m

    is_multi_month = len(month_buckets) > 1
    if not is_multi_month:
        return None, None, None, False

    qual_lists = {e.lower(): [] for e in OFFICIAL_EXPERTS}
    ach_lists = {e.lower(): [] for e in OFFICIAL_EXPERTS}
    inc_lists = {e.lower(): [] for e in OFFICIAL_EXPERTS}

    q_df_prep = pd.DataFrame()
    if df_q_all is not None and not df_q_all.empty and "Date" in df_q_all.columns and "Severity" in df_q_all.columns and "Expert Name" in df_q_all.columns:
        q_df_prep = df_q_all.copy()
        q_df_prep["_pdate"] = parse_sheet_dates(q_df_prep["Date"]).dt.date
        def _sev_d(sev):
            s = str(sev).strip().lower()
            if s == "critical": return 5.0
            elif s == "major": return 2.0
            elif s == "medium": return 1.0
            elif s == "minor": return 0.5
            return 0.0
        q_df_prep["_ded"] = q_df_prep["Severity"].apply(_sev_d)
        q_df_prep["_nexp"] = q_df_prep["Expert Name"].apply(normalize_expert_name).str.lower()

    b_df_prep = pd.DataFrame()
    if df_b_all is not None and not df_b_all.empty and "Date" in df_b_all.columns:
        b_df_prep = df_b_all.copy()
        b_df_prep["_pdate"] = parse_sheet_dates(b_df_prep["Date"]).dt.date
        b_col = "Bonus Score" if "Bonus Score" in b_df_prep.columns else ("Bouns Score" if "Bouns Score" in b_df_prep.columns else None)
        if b_col:
            b_df_prep["_bval"] = pd.to_numeric(b_df_prep[b_col], errors="coerce").fillna(0.0)
            b_df_prep["_nexp"] = b_df_prep["Agent_Name"].astype(str).apply(normalize_expert_name).str.lower()
            b_cat = b_df_prep["Bonus Category"] if "Bonus Category" in b_df_prep.columns else pd.Series("Quantity", index=b_df_prep.index)
            b_df_prep["_is_qual"] = b_cat.astype(str).str.lower().str.contains("quality|جودة|كواليت", na=False)
        else:
            b_df_prep = pd.DataFrame()

    out_df_prep = pd.DataFrame()
    out_src_col = None
    out_exp_col = None
    if out_req_df is not None and not out_req_df.empty:
        d_c = next((c for c in out_req_df.columns if "date" in c.lower() or "تاريخ" in c or "time" in c.lower() or "يوم" in c), None)
        out_src_col = next((c for c in out_req_df.columns if "source" in c.lower() or "مصدر" in c), None)
        out_exp_col = next((c for c in out_req_df.columns if "expert" in c.lower() or "agent" in c.lower() or "اسم" in c), None)
        if d_c and out_exp_col:
            out_df_prep = out_req_df.copy()
            out_df_prep["_pdate"] = parse_sheet_dates(out_df_prep[d_c]).dt.date
            out_df_prep["_nexp"] = out_df_prep[out_exp_col].fillna("").astype(str).apply(normalize_expert_name).str.lower()

    for m_s, m_e, _ in month_buckets:
        m_rost = get_roster_stats(roster_df, m_s, m_e)
        team_m_wd = sum(m_rost.get(e, {}).get("wd", 0) for e in OFFICIAL_EXPERTS)

        m_tix_df = df_tickets[(df_tickets["Date Only"] >= m_s) & (df_tickets["Date Only"] <= m_e)] if not df_tickets.empty else pd.DataFrame()
        m_tix_cnt = {}
        m_active_days = {}
        if not m_tix_df.empty:
            _low_ag = m_tix_df["Assigned By"].astype(str).str.strip().str.lower()
            for k, v in m_tix_df.groupby(_low_ag)["Request ID"].count().items():
                m_tix_cnt[str(k)] = int(v)
            for k, v in m_tix_df.groupby(_low_ag)["Date Only"].nunique().items():
                m_active_days[str(k)] = int(v)

        m_q_ded = {}
        if not q_df_prep.empty:
            sub_q = q_df_prep[(q_df_prep["_pdate"] >= m_s) & (q_df_prep["_pdate"] <= m_e)]
            if not sub_q.empty:
                m_q_ded = sub_q.groupby("_nexp")["_ded"].sum().to_dict()

        m_b_qty, m_b_qual = {}, {}
        if not b_df_prep.empty:
            sub_b = b_df_prep[(b_df_prep["_pdate"] >= m_s) & (b_df_prep["_pdate"] <= m_e)]
            if not sub_b.empty:
                m_b_qty = sub_b[~sub_b["_is_qual"]].groupby("_nexp")["_bval"].sum().to_dict()
                m_b_qual = sub_b[sub_b["_is_qual"]].groupby("_nexp")["_bval"].sum().to_dict()

        m_out = {}
        if not out_df_prep.empty:
            sub_o = out_df_prep[(out_df_prep["_pdate"] >= m_s) & (out_df_prep["_pdate"] <= m_e)]
            if not sub_o.empty:
                for n_e, grp in sub_o.groupby("_nexp"):
                    if not n_e or n_e == "nan": continue
                    j_c = grp[grp[out_src_col].astype(str).str.lower().str.contains("jhah", na=False)].shape[0] if out_src_col else 0
                    m_out[n_e] = j_c + (len(grp) - j_c)

        # Daily manual adjustments for this month slice
        m_adj = {exp: 0 for exp in OFFICIAL_EXPERTS}
        if "daily_adjustments" in overrides_store:
            tmp_d = m_s
            while tmp_d <= m_e:
                day_a = overrides_store["daily_adjustments"].get(tmp_d.strftime("%Y-%m-%d"), {})
                for ag, val in day_a.items():
                    if ag in m_adj: m_adj[ag] += int(val)
                tmp_d += timedelta(days=1)

        m_eff_wd = {}
        month_cpds = {}
        for exp in OFFICIAL_EXPERTS:
            el = exp.lower()
            wd = m_rost.get(exp, {}).get("wd", 0)
            tix = m_tix_cnt.get(el, 0) + m_adj.get(exp, 0)
            tot_c = tix + m_out.get(el, 0)
            if team_m_wd > 0:
                if wd > 0:
                    m_eff_wd[el] = wd
                    month_cpds[el] = tot_c / wd
            else:
                act_d = m_active_days.get(el, 0)
                if act_d > 0 and tot_c > 0:
                    m_eff_wd[el] = act_d
                    month_cpds[el] = tot_c / act_d

        if not month_cpds:
            continue

        m_target, _, _, _ = resolve_effective_target(m_s, m_e, overrides_store, target_val)
        m_mean_cpd = float(np.mean(list(month_cpds.values()))) if month_cpds else 0.0

        for exp in OFFICIAL_EXPERTS:
            el = exp.lower()
            if el not in month_cpds:
                continue
            cpd = month_cpds[el]
            base_ach = (cpd / m_target * 100.0) if m_target > 0 else ((cpd / m_mean_cpd * 100.0) if m_mean_cpd > 0 else 0.0)
            ach_m = base_ach + float(m_b_qty.get(el, 0.0))
            qual_m = min(100.0, max(0.0, 100.0 - float(m_q_ded.get(el, 0.0)) + float(m_b_qual.get(el, 0.0))))
            inc_m = _calc_incentive(ach_m, qual_m)

            ach_lists[el].append(ach_m)
            qual_lists[el].append(qual_m)
            inc_lists[el].append(inc_m)

    avg_q = {k: float(np.mean(v)) for k, v in qual_lists.items() if v}
    avg_a = {k: float(np.mean(v)) for k, v in ach_lists.items() if v}
    avg_i = {k: float(np.mean(v)) for k, v in inc_lists.items() if v}
    return avg_q, avg_a, avg_i, True

def get_period_adjustments(d_start, d_end):
    adjs = {exp: 0 for exp in OFFICIAL_EXPERTS}
    if "daily_adjustments" in run_overrides:
        curr_d = pd.to_datetime(d_start).date()
        end_d = pd.to_datetime(d_end).date()
        while curr_d <= end_d:
            d_str = curr_d.strftime("%Y-%m-%d")
            day_adjs = run_overrides["daily_adjustments"].get(d_str, {})
            for ag, v in day_adjs.items():
                if ag in adjs: adjs[ag] += v
            curr_d += timedelta(days=1)
    return adjs



# ══════════════════════════════════════════════════════════════════════════════════
#  SHARE CARD (نجم اليوم / نجوم الأسبوع كصورة جاهزة للواتساب)
# ══════════════════════════════════════════════════════════════════════════════════
_SHARE_CARD_HTML = r'''<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
@import url('https://fonts.googleapis.com/css2?family=Cairo:wght@600;700;800&display=swap');
*{box-sizing:border-box} body{margin:0;padding:4px;font-family:Cairo,Tahoma,Arial,sans-serif;background:transparent}
.bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
button{font-family:inherit;font-weight:700;font-size:14px;padding:9px 16px;border-radius:10px;border:0;cursor:pointer;color:#fff;background:linear-gradient(135deg,#2563eb,#4f46e5)}
button.alt{background:#16a34a}
#msg{font-size:13px;color:#64748b}
#out{width:100%;max-width:560px;border-radius:14px;display:block;box-shadow:0 6px 18px rgba(15,23,42,.25)}
</style></head><body>
<div class="bar"><button id="dl">⬇️ تحميل الصورة</button><button id="cp" class="alt">📋 نسخ الصورة</button><span id="msg">جاري تجهيز الصورة…</span></div>
<img id="out" alt="share card">
<script>
const SPEC = __SPEC__;
// <draw>
function fitFont(ctx, text, maxW, startPx, minPx, weight, F) {
  let px = startPx;
  while (px > minPx) { ctx.font = weight + ' ' + px + 'px ' + F; if (ctx.measureText(text).width <= maxW) break; px -= 2; }
  ctx.font = weight + ' ' + px + 'px ' + F; return px;
}
function wrapLines(ctx, text, maxW, maxLines) {
  const words = String(text).split(/\s+/).filter(Boolean), lines = []; let cur = '';
  for (const w of words) {
    const t = cur ? cur + ' ' + w : w;
    if (ctx.measureText(t).width <= maxW || !cur) cur = t; else { lines.push(cur); cur = w; }
  }
  if (cur) lines.push(cur);
  if (lines.length > maxLines) { const keep = lines.slice(0, maxLines); keep[maxLines - 1] += '…'; return keep; }
  return lines;
}
function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath(); ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
}
function initials(name) { return String(name).split(/\s+/).filter(Boolean).slice(0, 2).map(s => s[0].toUpperCase()).join(''); }
function drawPhoto(ctx, img, cx, cy, r, color, F, name) {
  ctx.save(); ctx.shadowColor = color; ctx.shadowBlur = 40; ctx.beginPath(); ctx.arc(cx, cy, r + 12, 0, Math.PI * 2);
  ctx.fillStyle = color; ctx.fill(); ctx.restore();
  ctx.save(); ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.closePath(); ctx.clip();
  if (img) {
    const iw = img.naturalWidth || img.width, ih = img.naturalHeight || img.height, side = Math.min(iw, ih);
    const sx = (iw - side) / 2, sy = Math.max(0, (ih - side) * 0.2);
    ctx.drawImage(img, sx, sy, side, side, cx - r, cy - r, r * 2, r * 2);
  } else {
    const g = ctx.createLinearGradient(cx - r, cy - r, cx + r, cy + r); g.addColorStop(0, '#334155'); g.addColorStop(1, '#0f172a');
    ctx.fillStyle = g; ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
    ctx.fillStyle = '#fff'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.font = '800 ' + Math.round(r * 0.8) + 'px ' + F;
    ctx.fillText(initials(name), cx, cy + r * 0.04);
  }
  ctx.restore();
  ctx.lineWidth = 8; ctx.strokeStyle = '#ffffff'; ctx.beginPath(); ctx.arc(cx, cy, r + 4, 0, Math.PI * 2); ctx.stroke();
}
function drawBadge(ctx, n, cx, cy, r, color, F) {
  ctx.save(); ctx.shadowColor = 'rgba(0,0,0,.4)'; ctx.shadowBlur = 12; ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2);
  ctx.fillStyle = color; ctx.fill(); ctx.restore();
  ctx.lineWidth = 5; ctx.strokeStyle = '#fff'; ctx.stroke();
  ctx.fillStyle = '#fff'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.font = '800 ' + Math.round(r * 1.15) + 'px ' + F;
  ctx.fillText(String(n), cx, cy + r * 0.06);
}
function drawNameBlock(ctx, name, stats, cx, y, maxW, namePx, F) {
  ctx.fillStyle = '#ffffff'; ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic';
  fitFont(ctx, name, maxW, namePx, 26, '800', F);
  let lines = [name];
  if (ctx.measureText(name).width > maxW) lines = wrapLines(ctx, name, maxW, 2);
  const lh = parseInt(ctx.font.match(/(\d+)px/)[1]) * 1.2;
  lines.forEach((l, i) => ctx.fillText(l, cx, y + i * lh));
  let yy = y + (lines.length - 1) * lh;
  if (stats) {
    ctx.font = '600 26px ' + F; ctx.fillStyle = 'rgba(255,255,255,.88)';
    wrapLines(ctx, stats, maxW, 2).forEach((l, i) => ctx.fillText(l, cx, yy + 46 + i * 34));
  }
}
function drawShareCard(ctx, W, H, spec, imgs, F) {
  F = F || 'Cairo, Tahoma, Arial, sans-serif';
  const bg = ctx.createLinearGradient(0, 0, W, H); bg.addColorStop(0, '#0b1d4d'); bg.addColorStop(0.55, '#1740b8'); bg.addColorStop(1, '#0ea5e9');
  ctx.fillStyle = bg; ctx.fillRect(0, 0, W, H);
  const glow = ctx.createRadialGradient(W / 2, H * 0.43, 40, W / 2, H * 0.43, W * 0.72);
  glow.addColorStop(0, 'rgba(245,158,11,.32)'); glow.addColorStop(1, 'rgba(245,158,11,0)'); ctx.fillStyle = glow; ctx.fillRect(0, 0, W, H);
  let seed = 7; const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  for (let i = 0; i < 46; i++) { ctx.beginPath(); ctx.arc(rnd() * W, rnd() * H, 2 + rnd() * 5, 0, Math.PI * 2); ctx.fillStyle = 'rgba(255,255,255,' + (0.08 + rnd() * 0.2) + ')'; ctx.fill(); }
  ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic';
  ctx.fillStyle = 'rgba(255,255,255,.7)'; ctx.font = '700 26px ' + F; ctx.fillText('AL-DAWAA  |  APPROVALS TEAM', W / 2, 78);
  ctx.fillStyle = '#fbbf24'; fitFont(ctx, spec.title, W - 140, 88, 48, '800', F); ctx.fillText(spec.title, W / 2, 184);
  ctx.font = '700 34px ' + F; const subW = ctx.measureText(spec.sub).width + 64;
  ctx.fillStyle = 'rgba(255,255,255,.14)'; roundRect(ctx, W / 2 - subW / 2, 214, subW, 54, 27); ctx.fill();
  ctx.fillStyle = '#ffffff'; ctx.fillText(spec.sub, W / 2, 252);
  const COL = ['#f59e0b', '#cbd5e1', '#d97706'], P = spec.people || [];
  if (spec.kind === 'day' && P[0]) {
    const cx = W / 2, cy = 520, r = 190;
    drawPhoto(ctx, imgs[0], cx, cy, r, COL[0], F, P[0].name); drawBadge(ctx, '★', cx + r * 0.72, cy + r * 0.72, 44, COL[0], F);
    drawNameBlock(ctx, P[0].name, P[0].stats, cx, 790, W - 160, 72, F);
  } else if (P.length) {
    const pos = [{ x: W / 2, y: 500, r: 150, np: 46 }, { x: W * 0.17, y: 560, r: 112, np: 34 }, { x: W * 0.83, y: 560, r: 112, np: 34 }];
    P.slice(0, 3).forEach((p, i) => {
      const q = pos[i];
      drawPhoto(ctx, imgs[i], q.x, q.y, q.r, COL[i], F, p.name); drawBadge(ctx, i + 1, q.x + q.r * 0.72, q.y + q.r * 0.72, i === 0 ? 38 : 30, COL[i], F);
      drawNameBlock(ctx, p.name, p.stats, q.x, q.y + q.r + 62, i === 0 ? 330 : 280, q.np, F);
    });
  }
  if (spec.caption) {
    ctx.font = '700 40px ' + F;
    const rtl = /[\u0600-\u06FF]/.test(spec.caption);
    try { ctx.direction = rtl ? 'rtl' : 'ltr'; } catch (e) {}
    const lines = wrapLines(ctx, spec.caption, W - 220, 2), ph = 40 + lines.length * 58;
    ctx.fillStyle = 'rgba(0,0,0,.28)'; roundRect(ctx, 70, H - ph - 56, W - 140, ph, 28); ctx.fill();
    ctx.fillStyle = '#ffffff'; ctx.textAlign = 'center';
    lines.forEach((l, i) => ctx.fillText(l, W / 2, H - ph - 56 + 62 + i * 58));
    try { ctx.direction = 'ltr'; } catch (e) {}
  }
}
// </draw>
function loadImg(src) {
  return new Promise(res => {
    if (!src) return res(null);
    const im = new Image(); if (!/^data:/.test(src)) im.crossOrigin = 'anonymous'; im.referrerPolicy = 'no-referrer';
    const t = setTimeout(() => res(null), 7000);
    im.onload = () => { clearTimeout(t); res(im); }; im.onerror = () => { clearTimeout(t); res(null); }; im.src = src;
  });
}
(async function () {
  const msg = document.getElementById('msg'), out = document.getElementById('out');
  try { await document.fonts.load('800 40px Cairo'); await document.fonts.load('700 30px Cairo'); } catch (e) {}
  const imgs = await Promise.all((SPEC.people || []).map(p => loadImg(p.photo)));
  const c = document.createElement('canvas'); c.width = 1080; c.height = 1080;
  drawShareCard(c.getContext('2d'), 1080, 1080, SPEC, imgs);
  c.toBlob(blob => {
    const url = URL.createObjectURL(blob); out.src = url; msg.textContent = 'الصورة جاهزة 1080×1080';
    document.getElementById('dl').onclick = () => { const a = document.createElement('a'); a.href = url; a.download = (SPEC.filename || 'star') + '.png'; document.body.appendChild(a); a.click(); a.remove(); };
    document.getElementById('cp').onclick = async () => {
      try { await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })]); msg.textContent = '✅ اتنسخت، الصق في الواتس'; }
      catch (e) { msg.textContent = 'النسخ مش متاح هنا: كليك يمين على الصورة ← Copy image'; }
    };
  }, 'image/png');
})();
</script></body></html>
'''

@st.cache_data(ttl=3600, show_spinner=False)
def _photo_for_card(url: str) -> str:
    """Photos are inlined as data URIs so the canvas can export a clean PNG (cross-site images would block the export)."""
    url = str(url or "").strip()
    if not url or url.startswith("data:image"): return url
    try:
        r = requests.get(url, timeout=5, headers={"User-Agent": "Mozilla/5.0"})
        ct = r.headers.get("content-type", "").split(";")[0].strip().lower()
        if r.status_code == 200 and ct.startswith("image/") and len(r.content) < 3_000_000:
            return f"data:{ct};base64," + base64.b64encode(r.content).decode("ascii")
    except Exception:
        pass
    return url

def _share_card(spec: dict, height: int = 700):
    import streamlit.components.v1 as components
    payload = json.dumps(spec, ensure_ascii=False).replace("</", "<\\/")
    components.html(_SHARE_CARD_HTML.replace("__SPEC__", payload), height=height, scrolling=False)

def _compute_top_performers_snapshot(df_all_tickets, df_q_all, df_b_all, roster_df, out_req_df, overrides_store, d_start, d_end, target_val, return_all=False):
    """Returns (latest_top_expert_dict_or_None, top3_list_of_dicts)."""
    if df_all_tickets is None or df_all_tickets.empty or "Date Only" not in df_all_tickets.columns:
        return None, []

    df_win = df_all_tickets[(df_all_tickets["Date Only"] >= d_start) & (df_all_tickets["Date Only"] <= d_end)].copy()
    if df_win.empty:
        return None, []

    # 1) Latest working day top performer in the selected range
    latest_top = None
    latest_day = df_win["Date Only"].dropna().max()
    if pd.notna(latest_day):
        df_day = df_win[(df_win["Date Only"] == latest_day) & (df_win["Assigned By"].isin(OFFICIAL_EXPERTS))].copy()
        if not df_day.empty:
            q_day_err = set()
            if df_q_all is not None and not df_q_all.empty and "Date" in df_q_all.columns and "Expert Name" in df_q_all.columns:
                q_p = parse_sheet_dates(df_q_all["Date"]).dt.date
                q_day_err = set(
                    df_q_all[q_p == latest_day]["Expert Name"]
                    .dropna()
                    .apply(normalize_expert_name)
                    .tolist()
                )
            d_grp = df_day.groupby("Assigned By").agg(
                Tickets=("Request ID", "count"),
                AFR=("Response Take (min)", "mean")
            ).reset_index()
            d_grp["Zero_Err"] = d_grp["Assigned By"].apply(lambda x: 1 if x not in q_day_err else 0)
            d_grp["AFR_fill"] = d_grp["AFR"].fillna(999999.0)
            d_grp = d_grp.sort_values(
                by=["Zero_Err", "Tickets", "AFR_fill", "Assigned By"],
                ascending=[False, False, True, True],
                kind="mergesort"
            )
            best_d = d_grp.iloc[0]
            latest_top = {
                "day": str(latest_day),
                "expert": str(best_d["Assigned By"]),
                "tickets": int(best_d["Tickets"]),
                "afr": fmt_m(best_d["AFR"]),
                "zero_err": bool(best_d["Zero_Err"] == 1),
            }

    # 2) Period Top 3 using the exact same Count + Quality + Quality Gate formula
    rost_cnt = get_roster_stats(roster_df, d_start, d_end)
    adjs_p = get_period_adjustments(d_start, d_end)

    q_ded_map = {}
    if df_q_all is not None and not df_q_all.empty and "Date" in df_q_all.columns and "Severity" in df_q_all.columns and "Expert Name" in df_q_all.columns:
        q_f = df_q_all.copy()
        q_f["_pd"] = parse_sheet_dates(q_f["Date"]).dt.date
        q_f = q_f[(q_f["_pd"] >= d_start) & (q_f["_pd"] <= d_end)]
        def _sd(sev):
            s = str(sev).strip().lower()
            if s == "critical": return 5.0
            elif s == "major": return 2.0
            elif s == "medium": return 1.0
            elif s == "minor": return 0.5
            return 0.0
        q_f["_ded"] = q_f["Severity"].apply(_sd)
        q_f["_ne"] = q_f["Expert Name"].apply(normalize_expert_name).str.lower()
        q_ded_map = q_f.groupby("_ne")["_ded"].sum().to_dict()

    b_qty_map, b_qual_map = {}, {}
    if df_b_all is not None and not df_b_all.empty and "Date" in df_b_all.columns:
        b_f = df_b_all.copy()
        b_f["_pd"] = parse_sheet_dates(b_f["Date"]).dt.date
        b_f = b_f[(b_f["_pd"] >= d_start) & (b_f["_pd"] <= d_end)]
        b_c = "Bonus Score" if "Bonus Score" in b_f.columns else ("Bouns Score" if "Bouns Score" in b_f.columns else None)
        if b_c and not b_f.empty:
            b_f["_bv"] = pd.to_numeric(b_f[b_c], errors="coerce").fillna(0.0)
            b_f["_ne"] = b_f["Agent_Name"].astype(str).apply(normalize_expert_name).str.lower()
            b_cat = b_f["Bonus Category"] if "Bonus Category" in b_f.columns else pd.Series("Quantity", index=b_f.index)
            is_q = b_cat.astype(str).str.lower().str.contains("quality|جودة|كواليت", na=False)
            b_qty_map = b_f[~is_q].groupby("_ne")["_bv"].sum().to_dict()
            b_qual_map = b_f[is_q].groupby("_ne")["_bv"].sum().to_dict()

    out_map = {}
    if out_req_df is not None and not out_req_df.empty:
        dc = next((c for c in out_req_df.columns if "date" in c.lower() or "تاريخ" in c or "time" in c.lower() or "يوم" in c), None)
        ec = next((c for c in out_req_df.columns if "expert" in c.lower() or "agent" in c.lower() or "اسم" in c), None)
        if dc and ec:
            of = out_req_df.copy()
            of["_pd"] = parse_sheet_dates(of[dc]).dt.date
            of = of[(of["_pd"] >= d_start) & (of["_pd"] <= d_end)]
            if not of.empty:
                of["_ne"] = of[ec].fillna("").astype(str).apply(normalize_expert_name).str.lower()
                out_map = of.groupby("_ne").size().to_dict()

    tix_win = df_win[df_win["Assigned By"].isin(OFFICIAL_EXPERTS)]
    tix_cnt_map = tix_win.groupby("Assigned By")["Request ID"].count().to_dict()

    rows = []
    for idx_e, exp in enumerate(OFFICIAL_EXPERTS):
        el = exp.lower()
        wd = int(rost_cnt.get(exp, {}).get("wd", 0))
        tix = int(tix_cnt_map.get(exp, 0)) + int(adjs_p.get(exp, 0))
        extra_c = int(out_map.get(el, 0))
        tot_c = tix + extra_c
        if wd <= 0 and tot_c <= 0:
            continue
        cpd = round(tot_c / max(1, wd), 1)
        rows.append({"expert": exp, "idx_e": idx_e, "wd": wd, "tickets": tix, "cpd": cpd})

    if not rows:
        return latest_top, []

    mean_cpd = float(np.mean([r["cpd"] for r in rows])) if rows else 0.0
    eff_t = float(target_val) if (target_val and float(target_val) > 0) else mean_cpd

    scored = []
    for r in rows:
        exp = r["expert"]
        el = exp.lower()
        base_ach = (r["cpd"] / eff_t * 100.0) if eff_t > 0 else 0.0
        ach = round(max(0.0, base_ach + float(b_qty_map.get(el, 0.0))), 1)
        qual = round(min(100.0, max(0.0, 100.0 - float(q_ded_map.get(el, 0.0)) + float(b_qual_map.get(el, 0.0)))), 1)
        tier, rscore = _calc_weighted_rank_metrics(ach, qual)
        scored.append({
            "expert": exp,
            "tier": tier,
            "rscore": rscore,
            "ach": ach,
            "qual": qual,
            "cpd": r["cpd"],
            "tickets": r["tickets"],
            "idx_e": r["idx_e"],
        })

    scored.sort(
        key=lambda x: (x["tier"], -x["rscore"], -x["ach"], -x["qual"], -x["cpd"], -x["tickets"], x["idx_e"], x["expert"])
    )
    return latest_top, (scored if return_all else scored[:3])

caption_text = f"{d_from} ({DAYS_AR.get(pd.to_datetime(d_from).day_name(), '')})" if d_from == d_to else f"{d_from}  →  {d_to}"
shift_badge = quick_shift if "quick_shift" in locals() else "All Day (24h)"
st.markdown(f"""
<div class="exec-header">
    <div class="exec-title-wrap">
        <div class="exec-icon">💊</div>
        <div>
            <div class="exec-title">In-Store Requests Command Center</div>
            <div class="exec-sub">AlDawaa Approvals Operations · Real-Time Analytics</div>
        </div>
    </div>
    <div class="exec-pills">
        <span class="status-pill"><span class="live-dot"></span> Live Synced ({len(df):,} records)</span>
        <span class="status-pill">📅 {caption_text}</span>
        <span class="status-pill">⏰ {shift_badge}</span>
    </div>
</div>
""", unsafe_allow_html=True)

if is_admin() and st.checkbox("🔍 كشف الطلبات غير المعروفة (Unknown Type)"):
    st.dataframe(df_raw[df_raw["Request Type"] == "Unknown Type"])

tabs_list = ["📈 Operational Insights"]
if is_admin(): tabs_list.extend(["🏪 Stores Analysis", "🔮 Workload Forecast", "👥 Team Performance & KPIs", "✏️ Manual Overrides", "🧑‍🤝‍🧑 Team Profiles", "🌟 Great Achievements", "⚖️ Period Comparison", "✉️ Motivation & Daily Emails"])
elif st.session_state.role == "expert": tabs_list.extend(["🏪 Stores Analysis", "👥 Team Performance & KPIs", "🧑‍🤝‍🧑 Team Profiles", "🌟 Great Achievements", "⚖️ Period Comparison"])
elif st.session_state.role == "supervisor": tabs_list.extend(["🏪 Stores Analysis", "🔮 Workload Forecast", "⚖️ Period Comparison"])   # administrative role: aggregate views only, no per-employee data


tabs = st.tabs(tabs_list)

# ── TAB 1 — Operational Insights ────────────────────────────
with tabs[0]:
    c1, c2 = st.columns(2)
    with c1: esc  = st.checkbox("🔥 Escalated Cases Only",    value=False, key="t1_esc")
    with c2: nesc = st.checkbox("🟢 Non-Escalated Cases Only", value=False, key="t1_nesc")

    dfm = df.copy(); dfm_prev = df_prev_all.copy()
    if esc and not nesc: dfm = dfm[dfm["Is Email"] == True]; dfm_prev = dfm_prev[dfm_prev["Is Email"] == True]
    elif nesc and not esc: dfm = dfm[dfm["Is Email"] == False]; dfm_prev = dfm_prev[dfm_prev["Is Email"] == False]

    global_period_adjs = get_period_adjustments(d_from, d_to)
    global_adj_total = sum(int(v) for v in global_period_adjs.values()) if not esc and not nesc else 0

    global_prev_adjs = get_period_adjustments(prev_d_from, prev_d_to)
    global_prev_adj_total = sum(int(v) for v in global_prev_adjs.values()) if not esc and not nesc else 0

    total = len(dfm) + global_adj_total
    ss    = dfm["Status"].astype(str).str.strip()
    ok    = dfm[ss.str.contains("Closed", na=False, case=False) & ~ss.str.contains("issue", na=False, case=False)].shape[0] + global_adj_total
    issue = dfm[ss.str.contains("Closed", na=False, case=False) & ss.str.contains("issue", na=False, case=False)].shape[0]
    
    curr_afr_val = dfm["Response Take (min)"].mean() if "Response Take (min)" in dfm.columns and not dfm.empty else 0
    curr_tat_val = dfm["Request Take (min)"].mean() if "Request Take (min)" in dfm.columns and not dfm.empty else 0
    
    ok_pct = (ok / total * 100) if total > 0 else 0
    issue_pct = (issue / total * 100) if total > 0 else 0
    stores_count = dfm[dfm["Store ID"] != "Unknown"]["Store ID"].nunique() if not dfm.empty else 0
    status_actions_sum = int(dfm["Status Count"].sum()) if not dfm.empty else 0
    curr_avg_per_day = (total + global_jhah + global_support) / delta_days if delta_days > 0 else 0
    
    prev_total = len(dfm_prev) + global_prev_adj_total
    ss_prev    = dfm_prev["Status"].astype(str).str.strip()
    prev_ok    = dfm_prev[ss_prev.str.contains("Closed", na=False, case=False) & ~ss_prev.str.contains("issue", na=False, case=False)].shape[0] + global_prev_adj_total
    prev_issue = dfm_prev[ss_prev.str.contains("Closed", na=False, case=False) & ss_prev.str.contains("issue", na=False, case=False)].shape[0]
    
    prev_afr_val = dfm_prev["Response Take (min)"].mean() if "Response Take (min)" in dfm_prev.columns and not dfm_prev.empty else 0
    prev_tat_val = dfm_prev["Request Take (min)"].mean() if "Request Take (min)" in df_prev_all.columns and not df_prev_all.empty else 0
    
    prev_ok_pct = (prev_ok / prev_total * 100) if prev_total > 0 else 0
    prev_issue_pct = (prev_issue / prev_total * 100) if prev_total > 0 else 0
    prev_stores_count = dfm_prev[dfm_prev["Store ID"] != "Unknown"]["Store ID"].nunique() if not dfm_prev.empty else 0
    prev_status_actions_sum = int(dfm_prev["Status Count"].sum()) if not dfm_prev.empty else 0
    prev_avg_per_day = (prev_total + prev_global_jhah + prev_global_support) / delta_days if delta_days > 0 else 0

    chg_total = calc_change(total, prev_total)
    chg_stores = calc_change(stores_count, prev_stores_count)
    chg_actions = calc_change(status_actions_sum, prev_status_actions_sum)
    chg_ok = ok_pct - prev_ok_pct  
    chg_issue = issue_pct - prev_issue_pct 
    chg_avg_per_day = calc_change(curr_avg_per_day, prev_avg_per_day)
    chg_afr = calc_change(curr_afr_val, prev_afr_val)
    chg_tat = calc_change(curr_tat_val, prev_tat_val)
    
    reopened_count = dfm["Is Reopen"].sum() if "Is Reopen" in dfm.columns else 0
    reopen_pct = (reopened_count / total * 100) if total > 0 else 0
    prev_reopened_count = dfm_prev["Is Reopen"].sum() if "Is Reopen" in dfm_prev.columns else 0
    prev_reopen_pct = (prev_reopened_count / prev_total * 100) if prev_total > 0 else 0
    chg_reopen = reopen_pct - prev_reopen_pct

    # Compute mini daily sparklines for KPI cards
    if not dfm.empty and "Date Only" in dfm.columns:
        _sp_grp = dfm.groupby("Date Only")
        _sp_vol = _sp_grp["Request ID"].count().tolist()[-14:]
        _sp_act = _sp_grp["Status Count"].sum().tolist()[-14:]
        _sp_afr = _sp_grp["Response Take (min)"].mean().fillna(0).tolist()[-14:] if "Response Take (min)" in dfm.columns else None
        _sp_tat = _sp_grp["Request Take (min)"].mean().fillna(0).tolist()[-14:] if "Request Take (min)" in dfm.columns else None
        _sp_reopen = _sp_grp["Is Reopen"].sum().tolist()[-14:] if "Is Reopen" in dfm.columns else None
    else:
        _sp_vol = _sp_act = _sp_afr = _sp_tat = _sp_reopen = None

    r1c1, r1c2, r1c3, r1c4, r1c5, r1c6 = st.columns(6)
    r2c1, r2c2, r2c3, r2c4, r2c5 = st.columns(5)
    
    r1c1.markdown(kpi_colored("Tickets Count",      f"{total:,}", "card-primary", chg_total, neutral=True, icon="🎫", spark=_sp_vol),     unsafe_allow_html=True)
    r1c2.markdown(kpi_colored("Total Actions",      f"{status_actions_sum:,}", "card-neutral", chg_actions, neutral=True, icon="⚡", spark=_sp_act),  unsafe_allow_html=True)
    r1c3.markdown(kpi_colored("Closed Completed",   f"{ok:,} <span style='font-size:1.0rem; opacity:0.75;'>({ok_pct:.1f}%)</span>",    "card-success", chg_ok, icon="✅"), unsafe_allow_html=True)
    r1c4.markdown(kpi_colored("Closed with Issue", f"{issue:,} <span style='font-size:1.0rem; opacity:0.75;'>({issue_pct:.1f}%)</span>", "card-danger", chg_issue, inverse=True, icon="⚠️"),     unsafe_allow_html=True)
    r1c5.markdown(kpi_colored("Reopen Rate", f"{int(reopened_count):,} <span style='font-size:1.0rem; opacity:0.75;'>({reopen_pct:.1f}%)</span>", "card-danger", chg_reopen, inverse=True, icon="🔄", spark=_sp_reopen), unsafe_allow_html=True)
    r1c6.markdown(kpi_colored("AFR (Avg Response)", fmt_m(curr_afr_val), "card-neutral", chg_afr, inverse=True, icon="⏱️", spark=_sp_afr),       unsafe_allow_html=True)
    
    r2c1.markdown(kpi_colored("Avg Service (TAT)", fmt_m(curr_tat_val),        "card-neutral", chg_tat, inverse=True, icon="🚀", spark=_sp_tat),       unsafe_allow_html=True)
    r2c2.markdown(kpi_colored("Stores Served",      f"{stores_count:,}", "card-neutral", chg_stores, neutral=True, icon="🏪"),  unsafe_allow_html=True)
    r2c3.markdown(kpi_colored("JHAH Requests", f"{global_jhah:,}", "card-neutral", neutral=True, icon="🏥"), unsafe_allow_html=True)
    r2c4.markdown(kpi_colored("Support Requests", f"{global_support:,}", "card-neutral", neutral=True, icon="🛟"), unsafe_allow_html=True)
    r2c5.markdown(kpi_colored("Avg Requests / Day",  f"{curr_avg_per_day:.1f}", "card-neutral", chg_avg_per_day, neutral=True, icon="📈", spark=_sp_vol), unsafe_allow_html=True)
    st.write("")

    # ── 0A. OFF-HOURS AFR EXCLUSION IMPACT CARD (BEFORE VS. AFTER) ──
    if "exclude_afr_window" in locals() and exclude_afr_window and not dfm.empty and "_Raw Response Take (min)" in dfm.columns:
        _raw_s = dfm["_Raw Response Take (min)"].dropna()
        _new_s = dfm["Response Take (min)"].dropna()
        _raw_afr = _raw_s.mean() if not _raw_s.empty else 0.0
        _new_afr = _new_s.mean() if not _new_s.empty else 0.0
        _raw_sla = ((_raw_s <= global_sla_afr).mean() * 100.0) if not _raw_s.empty else 0.0
        _new_sla = ((_new_s <= global_sla_afr).mean() * 100.0) if not _new_s.empty else 0.0
        _excl_cnt = int(len(_raw_s) - len(_new_s))
        _diff_min = _raw_afr - _new_afr
        _diff_pct = ((_diff_min / _raw_afr) * 100.0) if _raw_afr > 0 else 0.0
        _sla_gain = _new_sla - _raw_sla
        _es_lbl = f"{excl_afr_hours[0]}:00"
        _ee_lbl = f"{excl_afr_hours[1]}:00"
        with st.container(border=True):
            st.markdown(f"""
            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px;">
                <div style="font-size:1.05rem; font-weight:800; color:var(--ink);">🧪 Off-Hours AFR Impact Analysis <span style="font-size:0.82rem; font-weight:600; color:#2563eb;">(Excluded {_es_lbl} → {_ee_lbl} · {_excl_cnt:,} tickets masked)</span></div>
                <span style="padding:4px 12px; border-radius:999px; font-size:0.78rem; font-weight:800; background:rgba(16,185,129,0.14); color:#10b981; border:1px solid rgba(16,185,129,0.35);">AFR Improved by {_diff_pct:+.1f}% ({_diff_min:+.1f} min)</span>
            </div>
            <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap:12px;">
                <div style="background:var(--surface-2); padding:12px 14px; border-radius:12px; border-left:4px solid #64748b;">
                    <div style="font-size:0.74rem; color:var(--muted); font-weight:700; text-transform:uppercase;">AFR Before (All Hours)</div>
                    <div style="font-size:1.45rem; font-weight:800; color:var(--ink);">{fmt_m(_raw_afr)}</div>
                </div>
                <div style="background:var(--surface-2); padding:12px 14px; border-radius:12px; border-left:4px solid #10b981;">
                    <div style="font-size:0.74rem; color:var(--muted); font-weight:700; text-transform:uppercase;">AFR After Exclusion</div>
                    <div style="font-size:1.45rem; font-weight:800; color:#10b981;">{fmt_m(_new_afr)}</div>
                </div>
                <div style="background:var(--surface-2); padding:12px 14px; border-radius:12px; border-left:4px solid #64748b;">
                    <div style="font-size:0.74rem; color:var(--muted); font-weight:700; text-transform:uppercase;">SLA ≤{int(global_sla_afr)}m Before</div>
                    <div style="font-size:1.45rem; font-weight:800; color:var(--ink);">{_raw_sla:.1f}%</div>
                </div>
                <div style="background:var(--surface-2); padding:12px 14px; border-radius:12px; border-left:4px solid #2563eb;">
                    <div style="font-size:0.74rem; color:var(--muted); font-weight:700; text-transform:uppercase;">SLA ≤{int(global_sla_afr)}m After</div>
                    <div style="font-size:1.45rem; font-weight:800; color:#2563eb;">{_new_sla:.1f}% <span style="font-size:0.88rem; color:#10b981;">({_sla_gain:+.1f}%)</span></div>
                </div>
            </div>
            """, unsafe_allow_html=True)

    # ── 0B. MVP SPOTLIGHT (بطل آخر يوم عمل) ──
    if not dfm.empty and "Date Only" in dfm.columns:
        _latest_day = dfm["Date Only"].dropna().max()
        if pd.notna(_latest_day):
            _df_mvp = dfm[(dfm["Date Only"] == _latest_day) & (dfm["Assigned By"].isin(OFFICIAL_EXPERTS))].copy()
            if not _df_mvp.empty:
                _mvp_grp = _df_mvp.groupby("Assigned By").agg(
                    Tickets=("Request ID", "count"),
                    AFR=("Response Take (min)", "mean")
                ).reset_index()
                _q_latest = set()
                if not df_q_filtered.empty and "Parsed_Date" in df_q_filtered.columns:
                    _q_latest = set(df_q_filtered[df_q_filtered["Parsed_Date"] == _latest_day]["Display_Expert"].dropna().tolist())
                _mvp_grp["Zero_Err"] = _mvp_grp["Assigned By"].apply(lambda x: 0 if x in _q_latest else 1)
                _mvp_grp["AFR_fill"] = _mvp_grp["AFR"].fillna(999)
                _mvp_row = _mvp_grp.sort_values(by=["Zero_Err", "Tickets", "AFR_fill", "Assigned By"], ascending=[False, False, True, True], kind="mergesort").iloc[0]
                _mvp_name = str(_mvp_row["Assigned By"])
                _mvp_tix = int(_mvp_row["Tickets"])
                _mvp_afr = fmt_m(_mvp_row["AFR"])
                _mvp_photo = _get_expert_photo(_mvp_name)
                _mvp_q_badge = "✅ 100% Quality" if _mvp_row["Zero_Err"] == 1 else "⭐ Top Volume"
                _show_mvp_nums = is_admin() or (_mvp_name == my_agent_name())
                _mvp_badges_html = (
                    f'<span style="background:var(--surface); border:1.5px solid rgba(37,99,235,0.25); padding:9px 15px; border-radius:12px; font-size:0.95rem; font-weight:800; color:var(--ink); box-shadow:0 2px 6px rgba(0,0,0,0.04);">🎫 {_mvp_tix} تيكت</span>'
                    f'<span style="background:var(--surface); border:1.5px solid rgba(16,185,129,0.3); padding:9px 15px; border-radius:12px; font-size:0.95rem; font-weight:800; color:#10b981; box-shadow:0 2px 6px rgba(0,0,0,0.04);">⏱️ AFR {_mvp_afr}</span>'
                    f'<span style="background:var(--surface); border:1.5px solid rgba(245,158,11,0.35); padding:9px 15px; border-radius:12px; font-size:0.95rem; font-weight:800; color:#2563eb; box-shadow:0 2px 6px rgba(0,0,0,0.04);">{_mvp_q_badge}</span>'
                ) if _show_mvp_nums else (
                    f'<span style="background:var(--surface); border:1.5px solid #f59e0b66; padding:9px 18px; border-radius:999px; font-size:0.95rem; font-weight:800; color:#d97706;">🏆 Star of the Day</span>'
                )
                st.markdown(f"""
                <div style="background: linear-gradient(135deg, rgba(37,99,235,0.12) 0%, rgba(245,158,11,0.14) 55%, rgba(16,185,129,0.08) 100%); border: 2px solid rgba(245,158,11,0.45); border-radius: 20px; padding: 20px 24px; margin-bottom: 18px; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 18px; box-shadow: 0 10px 24px -6px rgba(245,158,11,0.16);">
                    <div style="display:flex; align-items:center; gap:18px;">
                        <img src="{html.escape(_mvp_photo)}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src='https://cdn-icons-png.flaticon.com/512/3135/3135715.png'" style="width:84px; height:84px; border-radius:50%; object-fit:cover; object-position:top; border:4px solid #f59e0b; padding:3px; box-shadow:0 6px 16px rgba(245,158,11,0.28);">
                        <div>
                            <div style="display:inline-block; background:rgba(245,158,11,0.18); color:#b45309; padding:3px 10px; border-radius:999px; font-size:0.8rem; font-weight:800; letter-spacing:0.04em; margin-bottom:6px;">🌟 MVP SPOTLIGHT · نجم آخر يوم عمل ({_latest_day})</div>
                            <div style="font-size:1.42rem; font-weight:900; color:var(--ink); line-height:1.25;">{html.escape(_mvp_name)}</div>
                            <div style="font-size:0.86rem; color:var(--muted); font-weight:600; margin-top:4px;">👏 تقدير خاص لأعلى أداء وتأثير في آخر يوم عمل</div>
                        </div>
                    </div>
                    <div style="display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
                        {_mvp_badges_html}
                    </div>
                </div>
                """, unsafe_allow_html=True)
    st.write("")
    
    # ── 0C. STARS OF THE WEEK (آخر أسبوع كامل سبت→جمعة — بنفس ترتيب الـ Scorecard) ──
    # آخر أسبوع كامل خلص: من السبت للجمعة (الأسبوع الجاري مايتحسبش غير لما يخلص)
    _wk_today = _att_today()
    _wk_cur_sat = _wk_today - timedelta(days=(_wk_today.weekday() - 5) % 7)
    _wk_from = _wk_cur_sat - timedelta(days=7)
    _wk_to = _wk_cur_sat - timedelta(days=1)
    if not df_raw.empty:
        _wk_target = resolve_effective_target(_wk_from, _wk_to, run_overrides, global_target)[0]
        _, _wk_all = _compute_top_performers_snapshot(
            df_raw, df_quality,
            df_bonus_raw if "df_bonus_raw" in globals() else pd.DataFrame(),
            df_roster, df_out_req, run_overrides, _wk_from, _wk_to, _wk_target,
            return_all=True,
        )
        _wk_top3 = []
        if _wk_all and "apply_new_rank" not in globals():
            _wk_top3 = [{"expert": s["expert"], "ach": s["ach"], "qual": s["qual"], "cpd": s["cpd"], "score": f"{s['rscore']:.1f}"} for s in _wk_all[:3]]
        elif _wk_all:
            _df_w = df_raw[(df_raw["Date Only"] >= _wk_from) & (df_raw["Date Only"] <= _wk_to) & (df_raw["Assigned By"].isin(OFFICIAL_EXPERTS))].copy()
            _em_w = _df_w.groupby("Assigned By")["Is Email"].sum().to_dict() if not _df_w.empty else {}
            _sc_w = pd.DataFrame({
                "Expert": [s["expert"] for s in _wk_all],
                "Tickets Count": [s["tickets"] for s in _wk_all],
                "Emails Count": [int(_em_w.get(s["expert"], 0)) for s in _wk_all],
                "% Achievement from Target": [f"{s['ach']:.1f}%" for s in _wk_all],
                "Service Quality": [f"{s['qual']:.1f}%" for s in _wk_all],
            })
            _sc_w, _ = apply_new_rank(_sc_w, _df_w)
            if "Rank" in _sc_w.columns:
                _cpd_w = {s["expert"]: s["cpd"] for s in _wk_all}
                for _, _r in _sc_w.head(3).iterrows():
                    _wk_top3.append({
                        "expert": _r["Expert"],
                        "ach": float(str(_r["% Achievement from Target"]).rstrip("%")),
                        "qual": float(str(_r["Service Quality"]).rstrip("%")),
                        "cpd": _cpd_w.get(_r["Expert"], 0),
                        "score": _r["Rank Score"],
                    })
        if _wk_top3:
            _fb_av = "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
            _wk_cards = ""
            for (_medal, _col), _s in zip([("🥇", "#f59e0b"), ("🥈", "#94a3b8"), ("🥉", "#d97706")], _wk_top3):
                _nm = _s["expert"]
                _ph = html.escape(_get_expert_photo(_nm))
                _can_see = is_admin() or _nm == my_agent_name()
                _sub = (f"🏅 {_s['score']} · 🎯 {_s['ach']:.0f}% · ✅ {_s['qual']:.1f}% · {_s['cpd']} cases/day"
                        if _can_see else "⭐ Star of the Week")
                _wk_cards += (
                    f'<div style="flex:1; min-width:210px; background:var(--surface); border:2px solid {_col}; '
                    f'border-radius:16px; padding:14px 16px; display:flex; align-items:center; gap:12px; box-shadow:var(--shadow);">'
                    f'<img src="{_ph}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\'{_fb_av}\'" '
                    f'style="width:64px; height:64px; border-radius:50%; object-fit:cover; object-position:top; border:3px solid {_col};">'
                    f'<div><div style="font-size:1.05rem; font-weight:800; color:var(--ink);">{_medal} {html.escape(_nm)}</div>'
                    f'<div style="font-size:0.8rem; color:var(--muted); font-weight:600; margin-top:3px;">{_sub}</div></div></div>'
                )
            st.markdown(
                f'<div style="font-size:1.05rem; font-weight:800; color:var(--ink); margin:6px 0 8px;">'
                f'🌟 Stars of the Week <span style="font-size:0.82rem; color:var(--muted); font-weight:600;">({_wk_from} → {_wk_to})</span></div>'
                f'<div style="display:flex; gap:14px; flex-wrap:wrap; margin-bottom:18px;">{_wk_cards}</div>',
                unsafe_allow_html=True,
            )

    # ── 0D. صورة جاهزة للواتساب (أدمن) ──
    if is_admin():
        with st.expander("📸 صورة جاهزة للواتساب (نجوم الأسبوع / نجم اليوم)", expanded=False):
            _sh_kind = st.radio("اختار الصورة", ["🌟 نجوم الأسبوع", "⭐ نجم اليوم"], horizontal=True, key="share_kind")
            _sh_c1, _sh_c2 = st.columns([1, 2])
            with _sh_c1: _sh_nums = st.checkbox("إظهار الأرقام على الصورة", value=False, key="share_nums")
            with _sh_c2: _sh_cap = st.text_input("جملة تحفيزية على الصورة (اختياري)", value="تسلم إيديكم يا أبطال 💪", key="share_cap")
            _sh_spec = None
            _wk3 = globals().get("_wk_top3")
            if "الأسبوع" in _sh_kind and _wk3:
                _sh_spec = {"kind": "week", "title": "STARS OF THE WEEK", "sub": f"{_wk_from}  →  {_wk_to}",
                            "caption": _sh_cap.strip(), "filename": f"stars-of-the-week-{_wk_to}",
                            "people": [{"name": s["expert"], "photo": _photo_for_card(_get_expert_photo(s["expert"])),
                                        "stats": (f"🏅 {s['score']} · 🎯 {s['ach']:.0f}% · {s['cpd']}/day" if _sh_nums else "")} for s in _wk3]}
            elif "اليوم" in _sh_kind and globals().get("_mvp_name"):
                _sh_spec = {"kind": "day", "title": "STAR OF THE DAY", "sub": str(_latest_day),
                            "caption": _sh_cap.strip(), "filename": f"star-of-the-day-{_latest_day}",
                            "people": [{"name": _mvp_name, "photo": _photo_for_card(_mvp_photo),
                                        "stats": (f"🎫 {_mvp_tix} tickets · ⏱️ AFR {_mvp_afr} · {_mvp_q_badge}" if _sh_nums else "")}]}
            if _sh_spec: _share_card(_sh_spec)
            else: st.info("مفيش بيانات كفاية لعمل الصورة دي في الفترة الحالية.")

    if is_admin():
        with st.expander("🛠️ System Debug Info (Admin Only)"):
            st.code(f"df_out_req Shape: {df_out_req.shape}")
            if not df_out_req.empty:
                st.write("Columns found:", df_out_req.columns.tolist())
                st.write("First 3 Parsed Dates:", df_out_req["Parsed_Date"].head(3).tolist() if "Parsed_Date" in df_out_req.columns else "Not parsed")
                st.write("Active Filter:", d_from, "to", d_to)
                st.write("Filtered rows count:", len(df_out_filtered) if 'df_out_filtered' in locals() else 0)

    req_counts, req_pct = pd.Series(dtype=int), pd.Series(dtype=float)
    if not dfm.empty:
        req_counts = dfm['Request Type'].value_counts()
        req_pct = (req_counts / len(dfm) * 100).round(1)
        dfm_work = dfm.copy()
        dfm_work["Response Tier"] = dfm_work["Response Take (min)"].apply(assign_time_tier)
        dfm_work["Service Tier"]  = dfm_work["Request Take (min)"].apply(assign_time_tier)
        bar_palette = ["#1e40af", "#3b82f6", "#0ea5e9", "#0284c7", "#0d9488", "#14b8a6", "#475569", "#64748b", "#8b5cf6", "#a855f7"]
        bar_labels, bar_values, bar_counts = list(req_pct.index), list(req_pct.values), [int(x) for x in req_counts.values]
        bar_colors  = [bar_palette[i % len(bar_palette)] for i in range(len(req_pct))]
        
        # ── حساب المقارنة مع الشهر السابق للرسم البياني ──
        try:
            prev_m_from_rt = (pd.to_datetime(d_from) - pd.DateOffset(months=1)).date()
            prev_m_to_rt = (pd.to_datetime(d_to) - pd.DateOffset(months=1)).date()
            df_prev_m_rt = df_raw[(df_raw["Date Only"] >= prev_m_from_rt) & (df_raw["Date Only"] <= prev_m_to_rt)].copy()
            if esc and not nesc: df_prev_m_rt = df_prev_m_rt[df_prev_m_rt["Is Email"] == True]
            elif nesc and not esc: df_prev_m_rt = df_prev_m_rt[df_prev_m_rt["Is Email"] == False]
            prev_req_counts = df_prev_m_rt['Request Type'].value_counts() if not df_prev_m_rt.empty else pd.Series(dtype=int)
        except:
            prev_req_counts = pd.Series(dtype=int)
            
        bar_trends = []
        for rt in bar_labels:
            c_val = req_counts.get(rt, 0)
            p_val = prev_req_counts.get(rt, 0)
            diff = c_val - p_val
            if pd.isna(p_val) or p_val == 0: bar_trends.append("")
            elif diff > 0: bar_trends.append(f"▲ (+{int(diff)})")
            elif diff < 0: bar_trends.append(f"▼ ({int(diff)})")
            else: bar_trends.append("")
        # ---------------------------------------------------
        
        SB_COLORS = {
            "Response Time": "#3b82f6", "Service Resolution": "#0ea5e9", 
            "Under 5 Mins": "#10b981", "5-10 Mins": "#22c55e", "10-15 Mins": "#84cc16",
            "15-30 Mins": "#f59e0b", "30-45 Mins": "#f97316", "45-60 Mins": "#ef4444", "Over 1 Hour": "#991b1b"
        }
        tier_order = ["Under 5 Mins", "5-10 Mins", "10-15 Mins", "15-30 Mins", "30-45 Mins", "45-60 Mins", "Over 1 Hour"]
        sb_payloads = {}   
        
        for rt in ["All Types"] + bar_labels:
            if rt == "All Types": sub, use_response = dfm_work.copy(), True
            else: sub, use_response = dfm_work[dfm_work["Request Type"] == rt].copy(), False
            if sub.empty: sb_payloads[rt] = {"ids": [], "labels": [], "parents": [], "values": [], "colors": []}; continue
            ids, lbl, par, val, col = [], [], [], [], []
            if use_response:
                rd, sd = sub.groupby("Response Tier").size(), sub.groupby("Service Tier").size()
                if rd.sum() > 0:
                    ids.append("Response Time"); lbl.append("Response Time"); par.append(""); val.append(int(rd.sum())); col.append(SB_COLORS["Response Time"])
                    for tier in tier_order:
                        if rd.get(tier, 0) > 0: ids.append(f"RT_{tier}"); lbl.append(tier); par.append("Response Time"); val.append(int(rd.get(tier, 0))); col.append(SB_COLORS.get(tier, "#cbd5e1"))
                if sd.sum() > 0:
                    ids.append("Service Resolution"); lbl.append("Service Resolution"); par.append(""); val.append(int(sd.sum())); col.append(SB_COLORS["Service Resolution"])
                    for tier in tier_order:
                        if sd.get(tier, 0) > 0: ids.append(f"SR_{tier}"); lbl.append(tier); par.append("Service Resolution"); val.append(int(sd.get(tier, 0))); col.append(SB_COLORS.get(tier, "#cbd5e1"))
            else:
                sd = sub.groupby("Service Tier").size()
                if sd.sum() > 0:
                    ids.append("Service Resolution"); lbl.append("Service Resolution"); par.append(""); val.append(int(sd.sum())); col.append(SB_COLORS["Service Resolution"])
                    for tier in tier_order:
                        if sd.get(tier, 0) > 0: ids.append(f"SR_{tier}"); lbl.append(tier); par.append("Service Resolution"); val.append(int(sd.get(tier, 0))); col.append(SB_COLORS.get(tier, "#cbd5e1"))
            sb_payloads[rt] = {"ids": ids, "labels": lbl, "parents": par, "values": val, "colors": col}

        import json as _json
        sb_payloads_json = _json.dumps(sb_payloads)
        bar_data_json = _json.dumps({"labels": bar_labels, "values": bar_values, "counts": bar_counts, "colors": bar_colors, "trends": bar_trends})
        component_height = max(650, len(bar_labels) * 55 + 100)

        _card_bg = "#111827" if _is_dark else "#ffffff"
        _card_bd = "#1f2937" if _is_dark else "#e2e8f0"
        _txt_pri = "#f8fafc" if _is_dark else "#1e293b"
        _txt_sec = "#cbd5e1" if _is_dark else "#334155"
        _txt_mut = "#94a3b8" if _is_dark else "#64748b"

        html_component = f"""
<!DOCTYPE html><html><head><meta charset="utf-8"><script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@500;600;700;800&display=swap');
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{ background: transparent; font-family: 'Inter', system-ui, sans-serif; overflow: hidden; padding: 2px; }}
#wrapper {{ display: flex; gap: 18px; width: 100%; height: {component_height}px; align-items: stretch; }}
.chart-card {{ background: {_card_bg}; border-radius: 16px; padding: 18px 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.06); border: 1px solid {_card_bd}; display: flex; flex-direction: column; min-width: 0; overflow: hidden; }}
#sunburst-col {{ flex: 5.2; }} #bar-col {{ flex: 4.8; }}
#sb-title {{ font-size: 1.15rem; font-weight: 800; color: {_txt_pri}; margin-bottom: 6px; min-height: 36px; line-height: 1.3; }}
#sb-title span {{ color: #3b82f6; font-size: 0.98rem; }}
#bar-title {{ font-size: 1.05rem; font-weight: 700; color: {_txt_pri}; margin-bottom: 4px; }}
#bar-hint {{ font-size: 0.82rem; color: {_txt_mut}; margin-bottom: 6px; }}
#sunburst-div, #bar-div {{ flex: 1; min-height: 0; width: 100%; }}
</style></head><body>
<div id="wrapper">
  <div id="sunburst-col" class="chart-card"><div id="sb-title">&#x23F1;&#xFE0F; Service Time Breakdown (AFR &amp; TAT)</div><div id="sunburst-div"></div></div>
  <div id="bar-col" class="chart-card"><div id="bar-title">&#x1F39B;&#xFE0F; Interactive Request Types</div><div id="bar-hint">&#x1F5B1;&#xFE0F; Click any bar to filter &bull; Click empty space to reset</div><div id="bar-div"></div></div>
</div>
<script>
const SB_PAYLOADS = {sb_payloads_json}; const BAR_DATA = {bar_data_json};
let selectedRt = "All Types"; let selectedBarIdx = null;
const maxBarVal = Math.max(...BAR_DATA.values, 10);
const barTrace = {{
  type: "bar", orientation: "h",
  x: BAR_DATA.values, y: BAR_DATA.labels, customdata: BAR_DATA.counts,
  text: BAR_DATA.values.map((v, i) => " " + BAR_DATA.counts[i] + " (" + v.toFixed(1) + "%)"),
  textposition: "outside", cliponaxis: false,
  textfont: {{ color: "{_txt_sec}", size: 12, family: "Inter, sans-serif" }},
  marker: {{ color: BAR_DATA.colors, opacity: BAR_DATA.colors.map(() => 1), line: {{ color: 'rgba(0,0,0,0.08)', width: 1 }} }},
  hovertemplate: "<b>%{{y}}</b><br>Tickets: %{{customdata}}<br>Share: %{{x:.1f}}%<extra></extra>"
}};
const barLayout = {{
  margin: {{ l: 8, r: 95, t: 10, b: 10 }}, bargap: 0.32, barcornerradius: 6,
  xaxis: {{ visible: false, range: [0, maxBarVal * 1.28] }},
  yaxis: {{ autorange: "reversed", tickfont: {{ size: 12, color: "{_txt_sec}" }}, fixedrange: true, automargin: true }},
  plot_bgcolor: "rgba(0,0,0,0)", paper_bgcolor: "rgba(0,0,0,0)",
  font: {{ color: "{_txt_pri}", family: "Inter, sans-serif" }}, autosize: true
}};
Plotly.newPlot("bar-div", [barTrace], barLayout, {{ displayModeBar: false, responsive: true }});

function buildTrace(rt) {{
  const d = SB_PAYLOADS[rt] || SB_PAYLOADS["All Types"];
  if (!d || d.labels.length === 0) return null;
  return {{
    type: "sunburst", ids: d.ids, labels: d.labels, parents: d.parents, values: d.values,
    branchvalues: "total", sort: false,
    marker: {{ colors: d.colors, line: {{ color: "{_card_bg}", width: 2 }} }},
    texttemplate: d.labels.map((lbl, i) => d.parents[i] === "" ? "<b>%{{label}}</b><br>%{{value:,}}" : "%{{label}}<br>%{{percentParent:.0%}}"),
    insidetextorientation: "radial",
    textfont: {{ size: 12, color: "#ffffff", family: "Inter, sans-serif" }},
    hovertemplate: "<b>%{{label}}</b><br>Tickets: %{{value:,}}<br>Share: %{{percentParent:.1%}}<extra></extra>",
    leaf: {{ opacity: 0.94 }}
  }};
}}
const sbLayout = {{ margin: {{ t: 10, b: 10, l: 10, r: 10 }}, paper_bgcolor: "rgba(0,0,0,0)", plot_bgcolor: "rgba(0,0,0,0)", font: {{ color: "{_txt_pri}", family: "Inter, sans-serif" }}, autosize: true }};
const allFrames = Object.keys(SB_PAYLOADS).map(rt => ({{ name: rt, data: [buildTrace(rt)] }})).filter(f => f.data[0] !== null);
Plotly.newPlot("sunburst-div", [buildTrace("All Types")], sbLayout, {{ displayModeBar: false, responsive: true }}).then(() => {{ Plotly.addFrames("sunburst-div", allFrames); }});

document.getElementById("bar-div").on("plotly_click", function(data) {{
  const clicked = data.points[0].y; const clickedIdx = data.points[0].pointIndex;
  if (selectedRt === clicked) {{ selectedRt = "All Types"; selectedBarIdx = null; }} else {{ selectedRt = clicked; selectedBarIdx = clickedIdx; }}
  Plotly.animate("sunburst-div", [selectedRt], {{ transition: {{ duration: 600, easing: "cubic-in-out" }}, frame: {{ duration: 600, redraw: true }} }});
  Plotly.restyle("bar-div", {{ "marker.opacity": [BAR_DATA.labels.map((_, i) => selectedRt === "All Types" ? 1 : (i === selectedBarIdx ? 1 : 0.25))] }});
  document.getElementById("sb-title").innerHTML = selectedRt === "All Types" ? "&#x23F1;&#xFE0F; Service Time Breakdown (AFR &amp; TAT)" : "&#x23F1;&#xFE0F; Service Time Breakdown (TAT)<br><span>&#x27A4; " + selectedRt + "</span>";
}});
document.getElementById("bar-div").on("plotly_deselect", function() {{
  if (selectedRt !== "All Types") {{
    selectedRt = "All Types"; selectedBarIdx = null;
    Plotly.animate("sunburst-div", [selectedRt], {{ transition: {{ duration: 600, easing: "cubic-in-out" }}, frame: {{ duration: 600, redraw: true }} }});
    Plotly.restyle("bar-div", {{ "marker.opacity": [BAR_DATA.labels.map(() => 1)] }});
    document.getElementById("sb-title").innerHTML = "&#x23F1;&#xFE0F; Service Time Breakdown (AFR &amp; TAT)";
  }}
}});
</script></body></html>
"""
        import streamlit.components.v1 as components
        components.html(html_component, height=component_height + 40, scrolling=False)

    st.divider()

    if not df_raw.empty:
        st.markdown("### ⏳ Ticket Volume, FRT & TAT over Daily Hours")
        df_flow_strict = df_raw[(df_raw["Date Only"] >= d_from) & (df_raw["Date Only"] <= d_to)].copy()
        if esc and not nesc: df_flow_strict = df_flow_strict[df_flow_strict["Is Email"] == True]
        elif nesc and not esc: df_flow_strict = df_flow_strict[df_flow_strict["Is Email"] == False]
            
        hrs = df_flow_strict.groupby("Hour").agg(
            Volume=("Request ID", "count"), 
            AR=("Response Take (min)" , "mean"),
            ST=("Request Take (min)", "mean")
        ).reset_index().set_index("Hour").reindex(range(24)).fillna(0).reset_index()
        
        hrs["Hour Label"] = ["12 AM" if h == 0 else ("12 PM" if h == 12 else (f"{h} AM" if h < 12 else f"{h - 12} PM")) for h in hrs["Hour"]]
        hrs["Avg_Vol"] = hrs["Volume"] / max(1, delta_days)
        
        fig_r = make_subplots(specs=[[{"secondary_y": True}]])
        fig_r.add_trace(go.Scatter(x=hrs["Hour Label"], y=hrs["Volume"], name="Volume", fill="tozeroy", line=dict(color="#3b82f6", width=2), customdata=hrs["Avg_Vol"], hovertemplate="Volume: %{y} (Avg: %{customdata:.1f}/day)<extra></extra>"), secondary_y=False)
        fig_r.add_trace(go.Scatter(x=hrs["Hour Label"], y=hrs["AR"], name="FRT (Avg Response)", mode="lines+markers", line=dict(color="#10b981", width=3, shape="spline"), hovertemplate="FRT: %{y:.1f} min<extra></extra>"), secondary_y=True)
        fig_r.add_trace(go.Scatter(x=hrs["Hour Label"], y=hrs["ST"], name="TAT (Avg Service)", mode="lines+markers", line=dict(color="#f59e0b", width=3, shape="spline"), hovertemplate="TAT: %{y:.1f} min<extra></extra>"), secondary_y=True)
        fig_r.update_layout(**THEME, margin=dict(l=10, r=10, t=55, b=10), height=550, hovermode="x unified", legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
        fig_r.update_yaxes(title_text="Volume (Tickets)", secondary_y=False); fig_r.update_yaxes(title_text="Time (min)", secondary_y=True)
        st.plotly_chart(fig_r, use_container_width=True)

        st.divider()
        st.markdown("### 📅 Daily Volume & Schedule Workload Analysis")
        st.markdown("""<div style="text-align: left; font-size: 1.1rem; margin-bottom: 1rem; color: #475569;"><strong>Agent Workload Indicator (Tickets per Agent):</strong><br><span style="display: inline-block; margin-right: 15px;"><span style="display:inline-block; width:14px; height:14px; background-color:#3b82f6; border-radius:3px; vertical-align:middle; margin-right:6px; margin-bottom:2px;"></span>Optimal (≤55)</span><span style="display: inline-block; margin-right: 15px;"><span style="display:inline-block; width:14px; height:14px; background-color:#eab308; border-radius:3px; vertical-align:middle; margin-right:6px; margin-bottom:2px;"></span>Moderate (56-60)</span><span style="display: inline-block; margin-right: 15px;"><span style="display:inline-block; width:14px; height:14px; background-color:#f97316; border-radius:3px; vertical-align:middle; margin-right:6px; margin-bottom:2px;"></span>High (61-63)</span><span style="display: inline-block; margin-right: 15px;"><span style="display:inline-block; width:14px; height:14px; background-color:#ef4444; border-radius:3px; vertical-align:middle; margin-right:6px; margin-bottom:2px;"></span>Severe (64-70)</span><span style="display: inline-block;"><span style="display:inline-block; width:14px; height:14px; background-color:#991b1b; border-radius:3px; vertical-align:middle; margin-right:6px; margin-bottom:2px;"></span>Excessive (>70)</span></div>""", unsafe_allow_html=True)
        
        df_workload = df_raw[(df_raw["Date Only"] >= d_from) & (df_raw["Date Only"] <= d_to)].copy()
        if esc and not nesc: df_workload = df_workload[df_workload["Is Email"] == True]
        elif nesc and not esc: df_workload = df_workload[df_workload["Is Email"] == False]
        dfm_shift = df_workload.copy(); dfm_shift["Shift Date"] = dfm_shift["Date Only"]
        daily_vol = dfm_shift.groupby("Shift Date").agg(Total_Tickets=("Request ID", "count")).reset_index()
        
        roster_date_map = {}
        if not df_roster.empty:
            for col in df_roster.columns:
                col_date = parse_col_date_header(col)
                if col_date:
                    roster_date_map[col_date] = col
        
        tracked_ids = [str(v).strip().lower() for v in EXPERT_ID_MAP.values()]
        def get_scheduled_agents(target_date):
            if target_date not in roster_date_map or df_roster.empty: return -1 
            col_name = roster_date_map[target_date]
            working_count = 0
            for _, row in df_roster.iterrows():
                if any(tid in " ".join([str(x).strip().lower() for x in row.values]) for tid in tracked_ids):
                    cell_val = str(row.get(col_name, "")).strip().lower()
                    if cell_val and cell_val not in EXCLUSION_LIST: working_count += 1
            return working_count
        
        daily_vol["Scheduled_Agents"] = daily_vol["Shift Date"].apply(get_scheduled_agents)
        active_df = dfm_shift[dfm_shift["Assigned By"].isin(OFFICIAL_EXPERTS)].groupby("Shift Date").agg(Actual_Agents=("Assigned By", "nunique")).reset_index()
        daily_vol = pd.merge(daily_vol, active_df, on="Shift Date", how="left")
        daily_vol["Actual_Agents"] = daily_vol["Actual_Agents"].fillna(0)
        daily_vol["Active_Agents"] = np.where(daily_vol["Scheduled_Agents"] != -1, daily_vol["Scheduled_Agents"], daily_vol["Actual_Agents"]).clip(1)
        daily_vol["Tickets per Agent"] = (daily_vol["Total_Tickets"] / daily_vol["Active_Agents"]).round(1)
        daily_vol["Date DT"] = pd.to_datetime(daily_vol["Shift Date"])
        daily_vol["Day Name"] = daily_vol["Date DT"].dt.day_name()
        DAY_COLORS = {"Saturday": "#64748b", "Sunday": "#1e40af", "Monday": "#2563eb", "Tuesday": "#3b82f6", "Wednesday": "#0ea5e9", "Thursday": "#0284c7", "Friday": "#475569"}
        daily_vol["Date Label"] = daily_vol.apply(lambda r: f"{r['Date DT'].strftime('%b %d')}<br><span style='color:{DAY_COLORS.get(r['Day Name'], '#1e293b')}'><b>({r['Day Name']})</b></span>", axis=1)
        daily_vol["Color"] = np.select([daily_vol["Tickets per Agent"] > 70, daily_vol["Tickets per Agent"] > 63, daily_vol["Tickets per Agent"] > 60, daily_vol["Tickets per Agent"] > 55], ["#991b1b", "#ef4444", "#f97316", "#eab308"], default="#3b82f6") 
        
        fig_d = make_subplots(specs=[[{"secondary_y": True}]])
        fig_d.add_trace(go.Bar(x=daily_vol["Date Label"], y=daily_vol["Total_Tickets"], text=daily_vol["Total_Tickets"], textposition='auto', marker_color=daily_vol["Color"], name="Total Tickets", showlegend=False, hovertemplate="<b>%{x}</b><br>Tickets: %{y}<extra></extra>"), secondary_y=False)
        fig_d.add_trace(go.Scatter(x=daily_vol["Date Label"], y=daily_vol["Tickets per Agent"], name="Tickets per Agent (Workload)", mode="lines+markers+text", text=daily_vol["Tickets per Agent"], textposition="top center", line=dict(color="#475569", width=3, shape="spline"), marker=dict(size=8, color="#1e293b"), hovertemplate="<b>%{x}</b><br>Tickets/Agent: %{y}<br>Scheduled Agents: %{customdata}<extra></extra>", customdata=daily_vol["Active_Agents"]), secondary_y=True)
        fig_d.update_layout(**THEME, margin=dict(l=10, r=10, t=55, b=10), height=480, xaxis_title="", hovermode="x unified", legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
        fig_d.update_yaxes(title_text="Total Tickets Count", secondary_y=False); fig_d.update_yaxes(title_text="Workload Ratio (Tickets/Agent)", secondary_y=True)
        st.plotly_chart(fig_d, use_container_width=True)

        st.write("")
        bento_c1, bento_c2 = st.columns(2)
        with bento_c1:
            with st.container(border=True):
                st.markdown("#### 🏥 Health Insurance (HIC) Distribution")
                df_hic_strict = df_raw[(df_raw["Date Only"] >= d_from) & (df_raw["Date Only"] <= d_to)].copy()
                if esc and not nesc: df_hic_strict = df_hic_strict[df_hic_strict["Is Email"] == True]
                elif nesc and not esc: df_hic_strict = df_hic_strict[df_hic_strict["Is Email"] == False]
                
                hic_counts = pd.DataFrame()
                if not df_hic_strict.empty:
                    hic_counts = df_hic_strict.groupby("HIC").agg(Volume=("Request ID", "count")).reset_index().sort_values(by="Volume", ascending=False) 
                    hic_counts["Pct"] = (hic_counts["Volume"] / hic_counts["Volume"].sum() * 100).round(1)
                    fig_hic = px.bar(hic_counts, x="HIC", y="Volume", text=hic_counts.apply(lambda r: f"{int(r['Volume']):,}<br>({r['Pct']}%)", axis=1), color_discrete_sequence=["#2563eb"], labels={"Volume": "Tickets Count", "HIC": "Insurance Provider"})
                    fig_hic.update_traces(textposition="outside", textfont_size=10, customdata=hic_counts["Pct"], hovertemplate="<b>%{x}</b><br>Tickets: %{y:,}<br>Share: %{customdata}%<extra></extra>")
                    fig_hic.update_layout(**THEME, margin=dict(l=10, r=10, t=30, b=10), height=420, xaxis_title="", yaxis_title="Volume", xaxis_tickangle=-35, showlegend=False)
                    st.plotly_chart(fig_hic, use_container_width=True)
                else: st.info("No insurance (HIC) records available for this period.")

        with bento_c2:
            with st.container(border=True):
                st.markdown("#### 📊 Average Service Time (TAT) by Type")
                if not dfm.empty and "Request Take (min)" in dfm.columns:
                    rt_tat_df = dfm.groupby("Request Type").agg(
                        Avg_TAT_min=("Request Take (min)", "mean"),
                        Volume=("Request ID", "count")
                    ).reset_index()
                    
                    rt_tat_df["Avg_TAT_hr"] = rt_tat_df["Avg_TAT_min"] / 60.0
                    rt_tat_df = rt_tat_df.sort_values(by="Avg_TAT_hr", ascending=False)
                    rt_tat_df = rt_tat_df[rt_tat_df["Volume"] > 0]
                    
                    if not rt_tat_df.empty:
                        color_palette = ["#1e40af", "#3b82f6", "#0ea5e9", "#0284c7", "#0d9488", "#14b8a6", "#475569", "#64748b", "#8b5cf6", "#a855f7"]
                        
                        fig_rt_tat = px.bar(
                            rt_tat_df, 
                            x="Request Type", 
                            y="Avg_TAT_hr", 
                            text=rt_tat_df["Avg_TAT_hr"].round(1).astype(str) + "h",
                            color="Request Type", 
                            color_discrete_sequence=color_palette,
                            labels={"Avg_TAT_hr": "Avg TAT (Hours)", "Request Type": "Request Category"}
                        )
                        fig_rt_tat.update_traces(textposition="outside", hovertemplate="<b>%{x}</b><br>Avg TAT: %{y:.1f} hrs<br>Volume: %{customdata} Requests<extra></extra>", customdata=rt_tat_df["Volume"])
                        fig_rt_tat.update_layout(
                            **THEME, margin=dict(l=10, r=10, t=30, b=10), height=420, xaxis_title="", yaxis_title="Avg TAT (Hours)", xaxis_tickangle=-35, showlegend=False
                        )
                        st.plotly_chart(fig_rt_tat, use_container_width=True)
                    else: st.info("No TAT data available for the selected filters.")

    # ── 2. SHIFT VS. SHIFT COMPARISON (3 CLINIC SHIFTS) ──
    st.write("")
    with st.container(border=True):
        st.markdown("#### 🌓 Shift vs. Shift Performance Comparison (مقارنة الشيفتات الثلاثة)")
        _df_sh = df_raw[(df_raw["Date Only"] >= d_from) & (df_raw["Date Only"] <= d_to)].copy()
        if sel_hic and not _df_sh.empty: _df_sh = _df_sh[_df_sh["HIC"].isin(sel_hic)]
        if sel_req_type and not _df_sh.empty: _df_sh = _df_sh[_df_sh["Request Type"].isin(sel_req_type)]
        if esc and not nesc: _df_sh = _df_sh[_df_sh["Is Email"] == True]
        elif nesc and not esc: _df_sh = _df_sh[_df_sh["Is Email"] == False]

        if not _df_sh.empty:
            def _map_clinic_shift(h):
                if 7 <= h <= 14: return "☕ Morning (7AM-3PM)"
                elif 15 <= h <= 22: return "🔥 Evening (3PM-11PM)"
                else: return "🌙 Night (11PM-7AM)"

            _shift_order = ["☕ Morning (7AM-3PM)", "🔥 Evening (3PM-11PM)", "🌙 Night (11PM-7AM)"]
            _df_sh["Clinic_Shift"] = _df_sh["Hour"].apply(_map_clinic_shift)
            _df_sh["_sla_ok"] = (_df_sh["Response Take (min)"] <= global_sla_afr).astype(float).where(_df_sh["Response Take (min)"].notna())

            _sh_agg = _df_sh.groupby("Clinic_Shift").agg(
                Volume=("Request ID", "count"),
                Avg_AFR=("Response Take (min)", "mean"),
                Avg_TAT=("Request Take (min)", "mean"),
                SLA_Pct=("_sla_ok", lambda s: s.mean() * 100.0)
            ).reindex(_shift_order).fillna(0).reset_index()
            _sh_total = max(1, _sh_agg["Volume"].sum())
            _sh_agg["Share (%)"] = (_sh_agg["Volume"] / _sh_total * 100.0).round(1)

            sh_c1, sh_c2 = st.columns([1.25, 1])
            with sh_c1:
                fig_sh = make_subplots(specs=[[{"secondary_y": True}]])
                fig_sh.add_trace(go.Bar(
                    x=_sh_agg["Clinic_Shift"], y=_sh_agg["Volume"], name="Tickets Volume",
                    text=_sh_agg.apply(lambda r: f"{int(r['Volume']):,} ({r['Share (%)']}%)", axis=1),
                    textposition="outside", marker_color=["#3b82f6", "#ef4444", "#6366f1"],
                    hovertemplate="<b>%{x}</b><br>Tickets: %{y:,}<extra></extra>"
                ), secondary_y=False)
                fig_sh.add_trace(go.Scatter(
                    x=_sh_agg["Clinic_Shift"], y=_sh_agg["Avg_AFR"].round(1), name="Avg AFR (min)",
                    mode="lines+markers+text", text=_sh_agg["Avg_AFR"].round(1).astype(str) + "m", textposition="top center",
                    line=dict(color="#10b981", width=3), marker=dict(size=9),
                    hovertemplate="Avg AFR: %{y:.1f} min<extra></extra>"
                ), secondary_y=True)
                fig_sh.add_trace(go.Scatter(
                    x=_sh_agg["Clinic_Shift"], y=_sh_agg["Avg_TAT"].round(1), name="Avg TAT (min)",
                    mode="lines+markers", line=dict(color="#f59e0b", width=3, dash="dot"), marker=dict(size=8),
                    hovertemplate="Avg TAT: %{y:.1f} min<extra></extra>"
                ), secondary_y=True)
                fig_sh.update_layout(**THEME, margin=dict(l=10, r=10, t=35, b=10), height=340, hovermode="x unified", legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
                fig_sh.update_yaxes(title_text="Tickets", secondary_y=False)
                fig_sh.update_yaxes(title_text="Time (min)", secondary_y=True)
                st.plotly_chart(fig_sh, use_container_width=True)

            with sh_c2:
                _sh_disp = pd.DataFrame({
                    "Shift": _sh_agg["Clinic_Shift"],
                    "Tickets": _sh_agg["Volume"].astype(int),
                    "Share": _sh_agg["Share (%)"].apply(lambda x: f"{x:.1f}%"),
                    "Avg AFR": _sh_agg["Avg_AFR"].apply(fmt_m),
                    "Avg TAT": _sh_agg["Avg_TAT"].apply(fmt_m),
                    f"SLA ≤{int(global_sla_afr)}m": _sh_agg["SLA_Pct"].round(1)
                })
                st.dataframe(
                    _sh_disp,
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        f"SLA ≤{int(global_sla_afr)}m": st.column_config.ProgressColumn(f"SLA ≤{int(global_sla_afr)}m", format="%.1f%%", min_value=0, max_value=100)
                    }
                )
                st.caption("💡 المقارنة تعرض الـ 3 شيفتات كاملة للفترة المختارة (بصرف النظر عن فلتر الساعات الجانبي) لسهولة المقارنة السريعة.")
        else:
            st.info("لا توجد بيانات متاحة لمقارنة الشيفتات في هذه الفترة.")

    # ── 3. SLA BREACH RADAR ──
    st.write("")
    with st.container(border=True):
        st.markdown(f"#### 🚨 SLA Breach Radar (تأخيرات الرد فوق {int(global_sla_afr)} دقيقة)")
        if not dfm.empty and "Response Take (min)" in dfm.columns:
            _df_breach = dfm[dfm["Response Take (min)"] > global_sla_afr].copy()
            _breach_cnt = len(_df_breach)
            _breach_pct = (_breach_cnt / len(dfm) * 100.0) if len(dfm) > 0 else 0.0

            if _breach_cnt == 0:
                st.success(f"🎉 ممتاز! صفر تأخيرات — جميع التيكتات في هذه الفترة تم الرد عليها خلال {int(global_sla_afr)} دقيقة أو أقل.")
            else:
                _df_breach = _df_breach.sort_values(by="Response Take (min)", ascending=False)
                _worst_hr = int(_df_breach["Hour"].value_counts().index[0])
                _worst_hr_lbl = "12 AM" if _worst_hr == 0 else ("12 PM" if _worst_hr == 12 else (f"{_worst_hr} AM" if _worst_hr < 12 else f"{_worst_hr - 12} PM"))
                _worst_hic = str(_df_breach["HIC"].value_counts().index[0])
                _max_delay = _df_breach["Response Take (min)"].max()

                rb1, rb2, rb3, rb4 = st.columns(4)
                rb1.metric("🚨 إجمالي التأخيرات", f"{_breach_cnt:,}", f"{_breach_pct:.1f}% من الإجمالي", delta_color="inverse")
                rb2.metric("⏳ أطول زمن رد", fmt_m(_max_delay))
                rb3.metric("⏰ أكثر ساعة تأخيراً", _worst_hr_lbl)
                rb4.metric("🏥 أكثر شركة تأمين متأخرة", _worst_hic)

                _br_base_cols = ["Request ID", "Request Date", "Hour", "Store ID", "HIC", "Request Type", "Assigned By", "Response Take (min)", "Request Take (min)", "Status"] if is_admin() else ["Request ID", "Request Date", "Hour", "Store ID", "HIC", "Request Type", "Response Take (min)", "Request Take (min)", "Status"]
                _br_cols = [c for c in _br_base_cols if c in _df_breach.columns]
                st.dataframe(
                    _df_breach[_br_cols].head(100),
                    use_container_width=True,
                    hide_index=True,
                    column_config={
                        "Response Take (min)": st.column_config.ProgressColumn("AFR Delay (min)", format="%.1f min", min_value=0, max_value=float(max(60, _max_delay))),
                        "Request Take (min)": st.column_config.ProgressColumn("TAT (min)", format="%.1f min", min_value=0, max_value=120),
                    }
                )
                if is_admin():
                    st.download_button(
                        f"📥 Download SLA Breaches ({_breach_cnt:,} tickets CSV)",
                        _df_breach[_br_cols].to_csv(index=False).encode("utf-8-sig"),
                        f"SLA_Breaches_{d_from}_to_{d_to}.csv",
                        "text/csv",
                        key="dl_sla_breaches"
                    )
        else:
            st.info("لا توجد بيانات زمن رد (AFR) للفحص في هذه الفترة.")

    st.divider()
    with st.expander("🔎 Live Interactive Ticket Explorer (Search & Drill-Down)", expanded=False):
        if not dfm.empty:
            ex_c1, ex_c2, ex_c3 = st.columns([2, 1.5, 1.5])
            with ex_c1:
                q_search = st.text_input("Search by Request ID, Store ID, or HIC", placeholder="e.g. 12345 or Bupa...", key="live_q_search")
            with ex_c2:
                q_status = st.multiselect("Status", sorted(dfm["Status"].dropna().unique()), key="live_q_status")
            with ex_c3:
                q_agent = st.multiselect("Agent", sorted(dfm["Assigned By"].dropna().unique()), key="live_q_agent") if is_admin() else []
            
            df_exp = dfm.copy()
            if q_search.strip():
                s_term = q_search.strip().lower()
                df_exp = df_exp[
                    df_exp["Request ID"].astype(str).str.lower().str.contains(s_term, na=False) |
                    df_exp["Store ID"].astype(str).str.lower().str.contains(s_term, na=False) |
                    df_exp["HIC"].astype(str).str.lower().str.contains(s_term, na=False)
                ]
            if q_status:
                df_exp = df_exp[df_exp["Status"].isin(q_status)]
            if q_agent:
                df_exp = df_exp[df_exp["Assigned By"].isin(q_agent)]
                
            st.caption(f"Showing {len(df_exp):,} matching tickets")
            _exp_base_cols = ["Request ID", "Request Date", "Store ID", "HIC", "Request Type", "Status", "Assigned By", "Response Take (min)", "Request Take (min)", "Is Reopen"] if is_admin() else ["Request ID", "Request Date", "Store ID", "HIC", "Request Type", "Status", "Response Take (min)", "Request Take (min)", "Is Reopen"]
            cols_show = [c for c in _exp_base_cols if c in df_exp.columns]
            st.dataframe(
                df_exp[cols_show].head(200),
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Response Take (min)": st.column_config.ProgressColumn("AFR (min)", format="%.1f min", min_value=0, max_value=60),
                    "Request Take (min)": st.column_config.ProgressColumn("TAT (min)", format="%.1f min", min_value=0, max_value=120),
                    "Is Reopen": st.column_config.CheckboxColumn("Reopened?"),
                }
            )
        else:
            st.info("No tickets match the current filters.")

    if is_admin():
        st.divider(); st.markdown("#### 📥 Export Operational Report")
        c_exp1, c_exp2 = st.columns(2)
        with c_exp1:
            base_metrics = [{"Metric": "Tickets Count", "Value": total}, {"Metric": "Stores Served", "Value": stores_count}, {"Metric": "Total Actions", "Value": status_actions_sum}, {"Metric": "Closed Completed", "Value": ok}, {"Metric": "Closed with Issue", "Value": issue}, {"Metric": "Avg Requests / Day", "Value": round(curr_avg_per_day, 1)}, {"Metric": "AFR", "Value": fmt_m(curr_afr_val)}, {"Metric": "TAT", "Value": fmt_m(curr_tat_val)}, {"Metric": "JHAH Requests", "Value": global_jhah}, {"Metric": "Support Requests", "Value": global_support}]
            if not dfm.empty:
                base_metrics.append({"Metric": "--- AVG REQUESTS PER WEEKDAY ---", "Value": ""})
                avg_per_weekday = dfm.groupby(['Date Only', 'Day Name']).size().reset_index(name='Tickets').groupby('Day Name')['Tickets'].mean().round(1)
                for d in ['Saturday', 'Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']: base_metrics.append({"Metric": f"Avg Requests ({d})", "Value": avg_per_weekday.get(d, 0)})
                base_metrics.append({"Metric": "--- REQUEST TYPES BREAKDOWN ---", "Value": ""})
                has_tat = "Request Take (min)" in dfm.columns
                rt_tat = dfm.groupby("Request Type")["Request Take (min)"].mean() if has_tat else pd.Series(dtype=float)
                for rt_name, rt_count in req_counts.items(): base_metrics.append({"Metric": f"Type: {rt_name}", "Value": f"{rt_count} Requests ({req_pct[rt_name]}%) | Avg TAT: {fmt_m(rt_tat.get(rt_name, 0)) if has_tat else '00:00:00'}"})
            st.download_button("📥 Download Operational Summary (CSV)", pd.DataFrame(base_metrics).to_csv(index=False).encode('utf-8-sig'), f"Operational_Summary_{d_from}_to_{d_to}.csv", "text/csv", use_container_width=True)
        with c_exp2:
            df_sc_g = df[df["Assigned By"].astype(str).str.strip().str.lower().isin([x.lower() for x in OFFICIAL_EXPERTS])].copy()
            sc_g = pd.DataFrame({"Expert": OFFICIAL_EXPERTS})
            if not df_sc_g.empty:
                df_sc_g["Assigned By"] = df_sc_g["Assigned By"].astype(str).str.strip().str.lower().map({x.lower(): x for x in OFFICIAL_EXPERTS})
                df_sc_g["_email_int"] = df_sc_g["Is Email"].fillna(False).astype(int)
                grp_g = df_sc_g.groupby("Assigned By")
                stats_g = pd.DataFrame(index=grp_g.groups.keys())
                stats_g["Tickets Count"] = grp_g["Request ID"].count()
                stats_g["Emails Count"] = grp_g["_email_int"].sum()
                sc_g = sc_g.merge(stats_g, left_on="Expert", right_index=True, how="left")
            else:
                sc_g["Tickets Count"] = 0; sc_g["Emails Count"] = 0
                
            sc_g["Tickets Count"] = sc_g["Tickets Count"].fillna(0).astype(int)
            sc_g["Emails Count"] = sc_g["Emails Count"].fillna(0).astype(int)
            
            period_adjs_g = run_overrides.get(PERIOD_KEY, {}).get("agent_adjustments", {})
            sc_g["Tickets Count"] = sc_g.apply(lambda row: row["Tickets Count"] + int(period_adjs_g.get(str(row["Expert"]).strip(), 0)), axis=1)
            sc_g["Working Days"] = sc_g["Expert"].apply(lambda x: curr_roster_counts.get(x, {}).get("wd", 0))
            sc_g["JHAH Requests"] = sc_g.apply(lambda row: int(float(out_req_dict.get(str(row["Expert"]).strip().lower(), {}).get("JHAH", 0) or 0)), axis=1)
            sc_g["Support Requests"] = sc_g.apply(lambda row: int(float(out_req_dict.get(str(row["Expert"]).strip().lower(), {}).get("Support Req", 0) or 0)), axis=1)
            
            total_cases_g = pd.to_numeric(sc_g["Tickets Count"], errors='coerce').fillna(0) + pd.to_numeric(sc_g["JHAH Requests"], errors='coerce').fillna(0) + pd.to_numeric(sc_g["Support Requests"], errors='coerce').fillna(0)
            sc_g["Cases/Day"] = (total_cases_g / pd.to_numeric(sc_g["Working Days"], errors='coerce').fillna(0).replace(0, 1)).round(1)
            
            mean_cases_g = float(sc_g["Cases/Day"].mean()) if not sc_g["Cases/Day"].empty else 0.0
            if pd.isna(mean_cases_g): mean_cases_g = 0.0
            
            def get_ach_g(val):
                try: v = float(val)
                except: return "0.0"
                if effective_target > 0: return f"{(v / effective_target * 100):.1f}"
                if mean_cases_g > 0: return f"{(v / mean_cases_g * 100):.1f}"
                return "0.0"
                
            _official_rank_idx_g = {name.lower(): idx for idx, name in enumerate(OFFICIAL_EXPERTS)}
            sc_g["Qty Bonus"] = sc_g["Expert"].apply(lambda x: float(expert_bonus_qty.get(str(x).strip().lower(), 0.0)))
            sc_g["Qual Bonus"] = sc_g["Expert"].apply(lambda x: float(expert_bonus_qual.get(str(x).strip().lower(), 0.0)))
            
            sc_g["Bonus Score"] = sc_g["Qty Bonus"] + sc_g["Qual Bonus"]
            _avg_qg_map, _avg_ag_map, _avg_ig_map, _is_multi_mg = compute_period_avg_metrics(
                df_sc_g, df_quality, df_bonus_raw if "df_bonus_raw" in globals() else pd.DataFrame(),
                df_roster, df_out_req, run_overrides, d_from, d_to, effective_target
            )
            if _is_multi_mg:
                sc_g["_ach_num_g"] = sc_g["Expert"].apply(lambda x: round(max(0.0, float(_avg_ag_map.get(str(x).strip().lower(), float(get_ach_g(sc_g.loc[sc_g["Expert"] == x, "Cases/Day"].iloc[0]))))), 1))
                sc_g["_qual_num_g"] = sc_g["Expert"].apply(lambda x: round(min(100.0, max(0.0, float(_avg_qg_map.get(str(x).strip().lower(), 100.0 - float(expert_quality_deductions.get(str(x).strip().lower(), 0.0)) + float(expert_bonus_qual.get(str(x).strip().lower(), 0.0)))))), 1))
            else:
                sc_g["_ach_num_g"] = (sc_g["Cases/Day"].apply(get_ach_g).astype(float) + sc_g["Qty Bonus"]).clip(lower=0.0).round(1)
                sc_g["_qual_num_g"] = (100.0 - sc_g["Expert"].apply(lambda x: float(expert_quality_deductions.get(str(x).strip().lower(), 0.0))) + sc_g["Qual Bonus"]).clip(lower=0.0, upper=100.0).round(1)
            sc_g["_inc_num_g"] = sc_g.apply(lambda row: _calc_incentive(row["_ach_num_g"], row["_qual_num_g"]), axis=1)
            sc_g["% Achievement from Target"] = sc_g["_ach_num_g"].apply(lambda v: f"{float(v):.1f}%")
            sc_g["Service Quality"] = sc_g["_qual_num_g"].apply(lambda v: f"{float(v):.1f}%")
            sc_g["Prospected Incentive"] = sc_g["_inc_num_g"].apply(_egp)
            
            _tm_g = sc_g.apply(lambda r: _calc_weighted_rank_metrics(r["_ach_num_g"], r["_qual_num_g"]), axis=1)
            sc_g["_tier_g"] = [x[0] for x in _tm_g]
            sc_g["_rscore_g"] = [x[1] for x in _tm_g]
            sc_g["_sort_cpd"] = pd.to_numeric(sc_g["Cases/Day"], errors="coerce").fillna(0.0)
            sc_g["_sort_tix"] = pd.to_numeric(sc_g["Tickets Count"], errors="coerce").fillna(0).astype(int)
            sc_g["_sort_roster_ord"] = sc_g["Expert"].apply(lambda x: _official_rank_idx_g.get(str(x).strip().lower(), 999))
            if global_rank_mode == "classic":
                sc_g.sort_values(
                    by=["_inc_num_g", "_qual_num_g", "_ach_num_g", "_sort_cpd", "_sort_tix", "_sort_roster_ord", "Expert"],
                    ascending=[False, False, False, False, False, True, True],
                    kind="mergesort",
                    inplace=True,
                )
            else:
                sc_g.sort_values(
                    by=["_tier_g", "_rscore_g", "_ach_num_g", "_qual_num_g", "_sort_cpd", "_sort_tix", "_sort_roster_ord", "Expert"],
                    ascending=[True, False, False, False, False, False, True, True],
                    kind="mergesort",
                    inplace=True,
                )
            sc_g.insert(0, "Rank", [str(i) for i in range(1, len(sc_g) + 1)])
            sc_g.drop(columns=["_tier_g", "_rscore_g", "_inc_num_g", "_qual_num_g", "_ach_num_g", "_sort_cpd", "_sort_tix", "_sort_roster_ord", "Qty Bonus", "Qual Bonus"], inplace=True, errors="ignore")
            
            cols_order = ["Rank"] + [c for c in sc_g.columns if c != "Rank"]
            sc_g = sc_g[cols_order]
            sc_g, _ = apply_new_rank(sc_g, df_sc_g)
            
            hic_pass = hic_counts if 'hic_counts' in locals() else pd.DataFrame()
            hrs_pass = hrs if 'hrs' in locals() else pd.DataFrame()
            dvol_pass = daily_vol if 'daily_vol' in locals() else pd.DataFrame()

            ppt_file_data, err_msg = generate_pptx_summary(
                d_from.strftime('%Y-%m-%d'), d_to.strftime('%Y-%m-%d'), total, curr_avg_per_day, ok, ok_pct, issue, issue_pct,
                fmt_m(curr_afr_val), fmt_m(curr_tat_val), stores_count, status_actions_sum, global_jhah, global_support,
                req_counts.to_dict(), req_pct.to_dict(), hic_pass, hrs_pass, dvol_pass, sc_g
            )
            
            if ppt_file_data:
                st.download_button("📊 Export to PowerPoint (PPTX)", data=ppt_file_data.getvalue(), file_name=f"Operational_Summary_{d_from}_to_{d_to}.pptx", mime="application/vnd.openxmlformats-officedocument.presentationml.presentation", use_container_width=True)
            else: st.warning(f"⚠️ {err_msg}")


# ── NEW TAB — Stores Analysis ────────────────────────────────────────
if "🏪 Stores Analysis" in tabs_list:
    st_idx = tabs_list.index("🏪 Stores Analysis")
    with tabs[st_idx]:
        st.markdown("### 🏪 Stores Performance & Bottlenecks Analysis")
        st.markdown("تحليل ذكي لأكثر الفروع نشاطاً والفروع التي تعاني من مشاكل متكررة (Reopens / Issues) لتوجيه التدريب المباشر.")
        st.divider()
        
        df_stores = df_raw[(df_raw["Date Only"] >= d_from) & (df_raw["Date Only"] <= d_to)].copy()
        df_stores = df_stores[df_stores["Store ID"].astype(str).str.lower() != "unknown"]
        
        if not df_stores.empty:
            df_stores["Is Issue"] = df_stores["Status"].astype(str).str.lower().str.contains("issue", na=False).astype(int)
            df_stores["Is Reopen Int"] = df_stores["Is Reopen"].fillna(False).astype(int)
            
            store_stats = df_stores.groupby("Store ID").agg(
                Volume=("Request ID", "count"),
                Reopens=("Is Reopen Int", "sum"),
                Issues=("Is Issue", "sum")
            ).reset_index()
            
            store_stats["Reopen Rate (%)"] = (store_stats["Reopens"] / store_stats["Volume"] * 100).round(1)
            
            sc1, sc2 = st.columns(2)
            with sc1:
                st.markdown("#### 🔝 أكثر 10 فروع فتحاً للطلبات (High Volume)")
                top_vol = store_stats.sort_values(by="Volume", ascending=False).head(10)
                fig_vol = px.bar(top_vol, x="Store ID", y="Volume", text="Volume", color_discrete_sequence=["#3b82f6"])
                fig_vol.update_traces(textposition="outside", hovertemplate="Store: %{x}<br>Requests: %{y}<extra></extra>")
                fig_vol.update_layout(**THEME, xaxis_type='category')
                st.plotly_chart(fig_vol, use_container_width=True)
                
            with sc2:
                st.markdown("#### ⚠️ أكثر 10 فروع إرجاعاً للطلبات (High Reopens)")
                top_reopen = store_stats[store_stats["Reopens"] > 0].sort_values(by="Reopens", ascending=False).head(10)
                if not top_reopen.empty:
                    fig_ro = px.bar(top_reopen, x="Store ID", y="Reopens", text="Reopens", color_discrete_sequence=["#ef4444"])
                    fig_ro.update_traces(textposition="outside", hovertemplate="Store: %{x}<br>Reopened: %{y}<extra></extra>")
                    fig_ro.update_layout(**THEME, xaxis_type='category')
                    st.plotly_chart(fig_ro, use_container_width=True)
                else:
                    st.success("لا توجد أي طلبات معادة (Reopens) في هذه الفترة!")
                    
            st.markdown("#### 📋 كشف تفصيلي بالفروع")
            st.dataframe(store_stats.sort_values(by="Volume", ascending=False), use_container_width=True, hide_index=True)
        else:
            st.info("لا توجد بيانات للفروع في هذه الفترة.")

# ── NEW TAB — Workload Forecast ────────────────────────────────────────
if "🔮 Workload Forecast" in tabs_list:
    wf_idx = tabs_list.index("🔮 Workload Forecast")
    with tabs[wf_idx]:
        st.markdown("### 🔮 Workload Forecasting (7-Day Projection)")
        st.markdown("تحليل ذكي يعتمد على الأنماط التاريخية لتوقع حجم العمل خلال الـ 7 أيام القادمة، مما يساعد في تخطيط الشيفتات والإجازات بكفاءة.")
        st.divider()
        
        if not df_raw.empty:
            # Calculate historical average per Day Name
            daily_counts = df_raw.groupby("Date Only").size().reset_index(name="Tickets")
            daily_counts["Day Name"] = pd.to_datetime(daily_counts["Date Only"]).dt.day_name()
            day_avg = daily_counts.groupby("Day Name")["Tickets"].mean().to_dict()
            
            last_date = df_raw["Date Only"].max()
            if pd.isna(last_date): last_date = pd.Timestamp.today().date()
            
            future_dates = [last_date + timedelta(days=i) for i in range(1, 8)]
            forecast_data = []
            for d in future_dates:
                d_name = pd.to_datetime(d).day_name()
                pred = int(day_avg.get(d_name, 0))
                forecast_data.append({"Date": d, "Day Name": DAYS_AR.get(d_name, d_name), "Predicted Volume": pred})
                
            df_forecast = pd.DataFrame(forecast_data)
            df_forecast["Date Label"] = df_forecast.apply(lambda r: f"{r['Date'].strftime('%b %d')}<br><b>({r['Day Name']})</b>", axis=1)
            
            c_f1, c_f2 = st.columns([2, 1])
            with c_f1:
                st.markdown("#### 📊 منحنى التوقعات اليومية")
                fig_f = go.Figure()
                fig_f.add_trace(go.Scatter(
                    x=df_forecast["Date Label"], y=df_forecast["Predicted Volume"],
                    mode="lines+markers+text", text=df_forecast["Predicted Volume"], textposition="top center",
                    line=dict(color="#8b5cf6", width=4, shape="spline", dash="dot"), marker=dict(size=10, color="#6d28d9"),
                    name="توقع حجم العمل", hovertemplate="%{x}<br>Expected: %{y} Tickets<extra></extra>"
                ))
                fig_f.update_layout(**THEME, margin=dict(l=10, r=10, t=10, b=10), height=350, yaxis_title="حجم التيكتات المتوقع")
                st.plotly_chart(fig_f, use_container_width=True)
            with c_f2:
                st.markdown("#### 🎯 ملخص الأسبوع")
                total_expected = df_forecast["Predicted Volume"].sum()
                peak_day = df_forecast.loc[df_forecast["Predicted Volume"].idxmax()] if not df_forecast.empty else None
                st.info(f"📦 إجمالي التيكتات: **{total_expected:,}**")
                if peak_day is not None:
                    st.error(f"🚨 أقصى ضغط: **{peak_day['Day Name']}** ({peak_day['Predicted Volume']} تيكت)")
                st.dataframe(df_forecast[["Date", "Day Name", "Predicted Volume"]].rename(columns={"Date": "التاريخ", "Day Name": "اليوم", "Predicted Volume": "المتوقع"}), hide_index=True, use_container_width=True)
                
        st.divider()
        st.markdown("### 🤖 مقترح جدول العمل الذكي (بناءً على 7 موظفين بـ 35 شيفت أسبوعياً)")
        
        c_ros1, c_ros2 = st.columns([1.5, 1])
        with c_ros1:
            st.markdown("#### 📅 توزيع الشيفتات الموصى به")
            if not df_raw.empty:
                    # 1. Base distribution: everyone works 5 days, 2 days off -> 35 total shifts
                    # We want to distribute 35 shifts across the 7 days to balance the workload.
                    # Workload = Predicted Volume / Scheduled Agents.
                    
                    # Start with 1 agent per day (7 shifts used)
                    shifts = {d: 1 for d in df_forecast['Day Name']}
                    remaining_shifts = 35 - 7
                    
                    # Greedily add shifts to the day with the highest current workload ratio
                    for _ in range(remaining_shifts):
                        # Find day with highest workload that hasn't reached 7 agents yet
                        max_wl_day = None
                        max_wl = -1
                        for d in df_forecast['Day Name']:
                            if shifts[d] < 7:
                                # calculate workload if we don't add this shift
                                vol = df_forecast.loc[df_forecast['Day Name'] == d, 'Predicted Volume'].values[0]
                                current_wl = vol / shifts[d]
                                if current_wl > max_wl:
                                    max_wl = current_wl
                                    max_wl_day = d
                        if max_wl_day:
                            shifts[max_wl_day] += 1
                    
                    roster_sugg = []
                    for idx, r in df_forecast.iterrows():
                        day = r["Day Name"]
                        vol = r["Predicted Volume"]
                        scheduled = shifts[day]
                        off_days = 7 - scheduled
                        expected_ratio = round(vol / scheduled, 1) if scheduled > 0 else 0
                        
                        status = "🟢 مثالي" if expected_ratio <= 55 else ("🟡 متوسط" if expected_ratio <= 60 else ("🟠 عالي" if expected_ratio <= 63 else "🔴 شديد"))
                        
                        # Shift distribution logic based on scheduled agents (9-hour shifts)
                        # Working hours: 07:00 AM to 01:00 AM
                        # Shifts: Morning (7 AM - 4 PM), Overlap (12 PM - 9 PM), Evening (4 PM - 1 AM)
                        if scheduled == 7: shift_dist = "ص: 2 | م: 3 | ل: 2"
                        elif scheduled == 6: shift_dist = "ص: 2 | م: 2 | ل: 2"
                        elif scheduled == 5: shift_dist = "ص: 1 | م: 2 | ل: 2"
                        elif scheduled == 4: shift_dist = "ص: 1 | م: 2 | ل: 1"
                        elif scheduled == 3: shift_dist = "ص: 1 | م: 1 | ل: 1"
                        elif scheduled == 2: shift_dist = "ص: 1 | م: 0 | ل: 1"
                        else: shift_dist = "ص: 1 | م: 0 | ل: 0"
                        
                        roster_sugg.append({
                            "اليوم": day,
                            "التيكتات المتوقعة": vol,
                            "الموظفين (الدوام)": scheduled,
                            "صباحي (7ص - 4م)": shift_dist.split(" | ")[0].replace("ص: ", ""),
                            "أوفرلاب (12م - 9م)": shift_dist.split(" | ")[1].replace("م: ", ""),
                            "مسائي (4م - 1ص)": shift_dist.split(" | ")[2].replace("ل: ", ""),
                            "إجازات (Off)": off_days,
                            "معدل (تيكت/موظف)": expected_ratio,
                            "مؤشر الضغط": status
                        })
                        
                    df_roster_ai = pd.DataFrame(roster_sugg)
                    df_roster_ai["Sort"] = df_roster_ai["اليوم"].map({"Saturday":0, "Sunday":1, "Monday":2, "Tuesday":3, "Wednesday":4, "Thursday":5, "Friday":6})
                    df_roster_ai = df_roster_ai.sort_values("Sort").drop(columns=["Sort"])
                    
                    def style_roster(row):
                        s = row["مؤشر الضغط"]
                        if "🔴" in s: return ['background-color: #fef2f2; color: #dc2626; font-weight: bold'] * len(row)
                        if "🟠" in s: return ['background-color: #fff7ed; color: #ea580c; font-weight: bold'] * len(row)
                        if "🟡" in s: return ['background-color: #fefce8; color: #ca8a04; font-weight: bold'] * len(row)
                        return ['background-color: #f0fdf4; color: #16a34a; font-weight: bold'] * len(row)
                        
                    st.dataframe(df_roster_ai.style.apply(style_roster, axis=1), hide_index=True, use_container_width=True)
                
        with c_ros2:
            st.markdown("#### ⏱️ استراتيجية تحسين سرعة الرد (FRT)")
            st.info('''
            **للقضاء على تكدس الطلبات (Bottlenecks) وتقليل الـ AFR، يجب اتباع الآتي:**
            
            **بناءً على توزيعة الشفتات في الجدول، النظام يعتمد 3 ورديات لتغطية الـ 24 ساعة ومنع التكدس:**
            
            1. **☕ الشفت الصباحي (7:00 ص - 3:00 م):**
               الفترة الأقل ضغطاً في اليوم. يتم الاكتفاء بالحد الأدنى (موظف أو اثنين) لاستقبال الطلبات المبكرة.
               
            2. **🔥 الشفت المسائي (3:00 م - 11:00 م):**
               هذه هي **فترة الذروة الكبرى** (Peak). الجدول يوجه النسبة الأكبر من التيم (حتى 4 موظفين) في هذا الشفت لقتل التكدس تماماً وتقليل الـ AFR.
               
            3. **🌙 الشفت الليلي (11:00 م - 7:00 ص):**
               شفت حيوي لضمان عدم ترحيل تيكتات ومشاكل فترة الليل لصباح اليوم التالي، ويجب توافر موظف واحد فيه أغلب أيام الأسبوع.
            ''')
            st.warning("💡 **ملاحظة:** يمكن قبول الإجازات بسهولة في الأيام ذات المؤشر 🟢، ويُمنع إعطاء إجازات في الأيام ذات المؤشر 🔴 أو 🟠 لضمان الـ SLA.")

        st.divider()
        st.markdown("### ⏰ خريطة الزحمة (متوسط التيكتات لكل ساعة)")
        st.markdown("الجدول يوضح متوسط عدد التيكتات المتوقعة في كل ساعة على مدار اليوم (باللون الأحمر لأوقات الذروة) لتعريف الموظف بأوقات الضغط:")
        
        if not df_raw.empty:
            total_historical_days = df_raw['Date Only'].nunique()
            if total_historical_days > 0:
                h_df = df_raw.groupby("Hour").size().reset_index(name="Tickets")
                h_df = h_df.set_index("Hour").reindex(range(24)).fillna(0).reset_index()
                h_df["Average Tickets"] = (h_df["Tickets"] / total_historical_days).round(1)
                
                def format_hour_ar(h):
                    if h == 0: return "12:00 منتصف الليل"
                    elif h == 12: return "12:00 ظهراً"
                    elif h < 12: return f"{h}:00 صباحاً"
                    else: return f"{h - 12}:00 مساءً"
                
                h_df["Hour Label"] = h_df["Hour"].apply(format_hour_ar)
                disp_h = h_df[["Hour Label", "Average Tickets"]].rename(columns={"Hour Label": "الساعة", "Average Tickets": "متوسط التيكتات"})
                
                max_val = disp_h["متوسط التيكتات"].max()
                
                c_h1, c_h2, c_h3 = st.columns(3)
                
                def bg_color(val):
                    try:
                        v = float(val)
                        intensity = min(1.0, max(0.0, v / max_val)) if max_val > 0 else 0
                        # Calculate a smooth red color (from white to solid red)
                        r = 255
                        g = int(255 * (1 - intensity * 0.85))
                        b = int(255 * (1 - intensity * 0.85))
                        text_color = "white" if intensity > 0.6 else "black"
                        return f'background-color: rgb({r},{g},{b}); color: {text_color}; font-weight: bold;'
                    except:
                        return ''
                        
                # Handle pandas version for styling
                style_method = 'map' if hasattr(disp_h.style, 'map') else 'applymap'
                
                with c_h1:
                    st.markdown("**🌙 شفت الليل والصباح الباكر**")
                    styled_1 = getattr(disp_h.iloc[0:8].style, style_method)(bg_color, subset=["متوسط التيكتات"]).format({"متوسط التيكتات": "{:.1f}"})
                    st.dataframe(styled_1, hide_index=True, use_container_width=True)
                with c_h2:
                    st.markdown("**☕ شفت الصباح والظهيرة**")
                    styled_2 = getattr(disp_h.iloc[8:16].style, style_method)(bg_color, subset=["متوسط التيكتات"]).format({"متوسط التيكتات": "{:.1f}"})
                    st.dataframe(styled_2, hide_index=True, use_container_width=True)
                with c_h3:
                    st.markdown("**🔥 شفت المساء (الذروة)**")
                    styled_3 = getattr(disp_h.iloc[16:24].style, style_method)(bg_color, subset=["متوسط التيكتات"]).format({"متوسط التيكتات": "{:.1f}"})
                    st.dataframe(styled_3, hide_index=True, use_container_width=True)


# ── TAB 2 — Team Performance and KPIs ─────────────────────────────

if "👥 Team Performance & KPIs" in tabs_list:
    with tabs[tabs_list.index("👥 Team Performance & KPIs")]:
        st.markdown("### 👥 Team Performance and KPIs")
        if is_admin():
            if has_explicit_target and effective_target > 0:
                st.caption(f"🎯 Target Basis: **{effective_target:.1f} Cases/Day** ({target_source_desc})")
            else:
                st.info("💡 **Daily Target = 0 (تلقائي):** يتم حالياً حساب نسبة التحقيق والحافز بناءً على **متوسط الفريق الشهري** تلقائياً. يمكنك تحديد رقم تارجت يومي ثابت من تبويب `✏️ Manual Overrides` إذا أردت التقييم على رقم محدد.")
        aname = my_agent_name()
        is_exp = (st.session_state.role == "expert" and aname)
        sel_agents_t2 = [] if is_exp else st.multiselect("Filter by Expert Name", sorted(df_raw["Assigned By"].dropna().unique()), key="t2_agents")
        
        target_agent_photo = aname if is_exp else (sel_agents_t2[0] if sel_agents_t2 and len(sel_agents_t2) == 1 else None)
        if target_agent_photo:
            p_photo = "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
            p_bio, p_role = "", "⭐ EXPERT"
            for u in st.session_state.db_users.values():
                if u.get("agent_name") == target_agent_photo or u.get("display_name") == target_agent_photo:
                    p_photo = u.get("photo", "") or p_photo
                    p_bio = u.get("bio", "")
                    p_role = "👑 ADMIN" if u.get('role') == 'admin' else ("👁️ SUPERVISOR" if u.get('role') == 'supervisor' else "⭐ EXPERT")
                    break
            st.markdown(f'''
            <div style="display: flex; align-items: center; background: #ffffff; padding: 1.2rem; border-radius: 12px; border: 1px solid #cbd5e1; margin-bottom: 1.5rem; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05);">
                <img src="{p_photo}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src='https://cdn-icons-png.flaticon.com/512/3135/3135715.png'" style="width: 85px; height: 85px; border-radius: 50%; object-fit: cover; object-position: top; border: 3px solid #2563eb; padding: 2px; margin-right: 1.5rem;">
                <div>
                    <h2 style="margin: 0 !important; padding: 0 !important; font-size: 1.6rem !important; color: #0f172a;">{target_agent_photo}</h2>
                    <span style="color: #64748b; font-weight: 700; font-size: 0.95rem;">{p_role}</span>
                    <p style="margin: 0.4rem 0 0 0 !important; color: #475569; font-style: italic; font-size: 0.95rem;">"{p_bio}"</p>
                </div>
            </div>
            ''', unsafe_allow_html=True)
            
            if target_agent_photo and 'df_b_filtered' in globals() and not df_b_filtered.empty:
                my_bonus = df_b_filtered[df_b_filtered['Norm_Expert'] == normalize_expert_name(target_agent_photo).lower()].copy()
                if not my_bonus.empty:
                    total_qty = my_bonus[~my_bonus['Bonus Category'].astype(str).str.lower().str.contains('quality|جودة|كواليت', na=False)]['Bonus Score'].sum()
                    total_qual = my_bonus[my_bonus['Bonus Category'].astype(str).str.lower().str.contains('quality|جودة|كواليت', na=False)]['Bonus Score'].sum()
                    
                    msg = "🌟 مجهود رائع! تمت إضافة "
                    if total_qty > 0: msg += f"({total_qty}) نقطة للإنتاجية "
                    if total_qty > 0 and total_qual > 0: msg += "و "
                    if total_qual > 0: msg += f"({total_qual}) نقطة للجودة "
                    msg += "هذا الشهر."
                    
                    st.success(msg, icon="🏆")
                    with st.expander("📋 عرض تفاصيل نقاط البونص", expanded=False):
                        disp_bonus = my_bonus[['Date', 'Bonus Category', 'Bonus Score', 'Note']].copy()
                        disp_bonus.rename(columns={'Date': 'التاريخ', 'Bonus Category': 'فئة البونص', 'Bonus Score': 'النقاط', 'Note': 'ملاحظات'}, inplace=True)
                        st.dataframe(disp_bonus, use_container_width=True, hide_index=True)
        
        scope_agents = [aname] if is_exp else (sel_agents_t2 if sel_agents_t2 else OFFICIAL_EXPERTS)
        period_adjs = get_period_adjustments(d_from, d_to)
        total_kpi_adj = sum(int(period_adjs.get(agent, 0)) for agent in scope_agents)
        prev_total_kpi_adj = sum(int(get_period_adjustments(prev_d_from, prev_d_to).get(agent, 0)) for agent in scope_agents)
        
        df_kpi, df_kpi_prev = df.copy(), df_prev_all.copy()
        if is_exp: df_kpi = df_kpi[df_kpi["Assigned By"] == aname]; df_kpi_prev = df_kpi_prev[df_kpi_prev["Assigned By"] == aname]
        elif sel_agents_t2: df_kpi = df_kpi[df_kpi["Assigned By"].isin(sel_agents_t2)]; df_kpi_prev = df_kpi_prev[df_kpi_prev["Assigned By"].isin(sel_agents_t2)]
            
        total_kpi, prev_kpi_total = len(df_kpi) + total_kpi_adj, len(df_kpi_prev) + prev_total_kpi_adj
        kpi_ss, kpi_ss_prev = df_kpi["Status"].astype(str).str.strip(), df_kpi_prev["Status"].astype(str).str.strip()
        kpi_ok = df_kpi[kpi_ss.str.contains("Closed", na=False, case=False) & ~kpi_ss.str.contains("issue", na=False, case=False)].shape[0] + total_kpi_adj
        prev_kpi_ok = df_kpi_prev[kpi_ss_prev.str.contains("Closed", na=False, case=False) & ~kpi_ss_prev.str.contains("issue", na=False, case=False)].shape[0] + prev_total_kpi_adj
        kpi_iss = df_kpi[kpi_ss.str.contains("Closed", na=False, case=False) & kpi_ss.str.contains("issue", na=False, case=False)].shape[0]
        prev_kpi_iss = df_kpi_prev[kpi_ss_prev.str.contains("Closed", na=False, case=False) & kpi_ss_prev.str.contains("issue", na=False, case=False)].shape[0]
        
        kpi_curr_afr_val = df_kpi["Response Take (min)"].mean() if "Response Take (min)" in df_kpi.columns and not df_kpi.empty else 0
        kpi_curr_tat_val = df_kpi["Request Take (min)"].mean() if "Request Take (min)" in df_kpi.columns and not df_kpi.empty else 0
        prev_kpi_afr_val = df_kpi_prev["Response Take (min)"].mean() if "Response Take (min)" in df_kpi_prev.columns and not df_kpi_prev.empty else 0
        prev_kpi_tat_val = df_kpi_prev["Request Take (min)"].mean() if "Request Take (min)" in df_kpi_prev.columns and not df_kpi_prev.empty else 0
        
        kpi_ok_pct, kpi_iss_pct = (kpi_ok / total_kpi * 100) if total_kpi > 0 else 0, (kpi_iss / total_kpi * 100) if total_kpi > 0 else 0
        prev_kpi_ok_pct, prev_kpi_iss_pct = (prev_kpi_ok / prev_kpi_total * 100) if prev_kpi_total > 0 else 0, (prev_kpi_iss / prev_kpi_total * 100) if prev_kpi_total > 0 else 0

        df_sc = df[df["Assigned By"].astype(str).str.strip().str.lower().isin([x.lower() for x in OFFICIAL_EXPERTS])].copy()
        sc = pd.DataFrame({"Expert": OFFICIAL_EXPERTS})
        if not df_sc.empty:
            df_sc["Assigned By"] = df_sc["Assigned By"].astype(str).str.strip().str.lower().map({x.lower(): x for x in OFFICIAL_EXPERTS})
            df_sc["_email_int"] = df_sc["Is Email"].fillna(False).astype(int)
            grp = df_sc.groupby("Assigned By")
            stats = pd.DataFrame(index=grp.groups.keys())
            stats["Tickets Count"] = grp["Request ID"].count()
            stats["Emails Count"] = grp["_email_int"].sum()
            df_sc["_reopen_int"] = df_sc["Is Reopen"].fillna(False).astype(int)
            stats["Reopen Rate"] = (grp["_reopen_int"].sum() / stats["Tickets Count"].replace(0, 1)) * 100.0
            stats["_Service_Time_val"] = grp["Request Take (min)"].mean() if "Request Take (min)" in df_sc.columns else 0
            stats["_AFR_val"] = grp["Response Take (min)"].mean() if "Response Take (min)" in df_sc.columns else 0
            sc = sc.merge(stats, left_on="Expert", right_index=True, how="left")
        else: 
            sc["Tickets Count"] = 0; sc["Emails Count"] = 0
            sc["_Service_Time_val"], sc["_AFR_val"] = 0, 0
            
        sc["Tickets Count"] = sc["Tickets Count"].fillna(0).astype(int)
        sc["Emails Count"] = sc["Emails Count"].fillna(0).astype(int)
        sc["Reopen Rate"] = sc.get("Reopen Rate", 0.0).fillna(0.0).astype(float).round(1)
        sc["Tickets Count"] = sc.apply(lambda row: row["Tickets Count"] + int(period_adjs.get(str(row["Expert"]).strip(), 0)), axis=1)

        sc["Working Days"] = sc["Expert"].apply(lambda x: curr_roster_counts.get(x, {}).get("wd", 0))
        sc["Off Days"] = sc["Expert"].apply(lambda x: curr_roster_counts.get(x, {}).get("off", 0))
        sc["Annual Leaves"] = sc["Expert"].apply(lambda x: curr_roster_counts.get(x, {}).get("ann", 0))
        sc["Casual Leaves"] = sc["Expert"].apply(lambda x: curr_roster_counts.get(x, {}).get("cas", 0))
        sc["Sick Leaves"] = sc["Expert"].apply(lambda x: curr_roster_counts.get(x, {}).get("sick", 0))
        sc["AFR"], sc["Service Time"] = sc["_AFR_val"].fillna(0).apply(fmt_m), sc["_Service_Time_val"].fillna(0).apply(fmt_m)
        sc["JHAH Requests"] = sc.apply(lambda row: int(float(out_req_dict.get(str(row["Expert"]).strip().lower(), {}).get("JHAH", 0) or 0)), axis=1)
        sc["Support Requests"] = sc.apply(lambda row: int(float(out_req_dict.get(str(row["Expert"]).strip().lower(), {}).get("Support Req", 0) or 0)), axis=1)
        
        sc = sc[(pd.to_numeric(sc["Working Days"], errors='coerce').fillna(0) > 0) | ((pd.to_numeric(sc["Tickets Count"], errors='coerce').fillna(0) + pd.to_numeric(sc["JHAH Requests"], errors='coerce').fillna(0) + pd.to_numeric(sc["Support Requests"], errors='coerce').fillna(0)) > 0)].copy()
        total_cases = pd.to_numeric(sc["Tickets Count"], errors='coerce').fillna(0) + pd.to_numeric(sc["JHAH Requests"], errors='coerce').fillna(0) + pd.to_numeric(sc["Support Requests"], errors='coerce').fillna(0)
        sc["Cases/Day"] = (total_cases / pd.to_numeric(sc["Working Days"], errors='coerce').fillna(0).replace(0, 1)).round(1)
            
        mean_cases_val = float(sc["Cases/Day"].mean()) if not sc["Cases/Day"].empty else 0.0
        if pd.isna(mean_cases_val): mean_cases_val = 0.0
        
        def get_ach(val):
            try: v = float(val)
            except: return "0.0"
            if effective_target > 0: return f"{(v / effective_target * 100):.1f}"
            if mean_cases_val > 0: return f"{(v / mean_cases_val * 100):.1f}"
            return "0.0"
            
        _official_rank_idx = {name.lower(): idx for idx, name in enumerate(OFFICIAL_EXPERTS)}
        sc["Qty Bonus"] = sc["Expert"].apply(lambda x: float(expert_bonus_qty.get(str(x).strip().lower(), 0.0)))
        sc["Qual Bonus"] = sc["Expert"].apply(lambda x: float(expert_bonus_qual.get(str(x).strip().lower(), 0.0)))

        sc["Bonus Score"] = sc["Qty Bonus"] + sc["Qual Bonus"]
        _avg_q_map, _avg_a_map, _avg_i_map, _is_multi_m = compute_period_avg_metrics(
            df_sc, df_quality, df_bonus_raw if "df_bonus_raw" in globals() else pd.DataFrame(),
            df_roster, df_out_req, run_overrides, d_from, d_to, effective_target
        )
        if _is_multi_m:
            sc["_ach_num"] = sc["Expert"].apply(lambda x: round(max(0.0, float(_avg_a_map.get(str(x).strip().lower(), float(get_ach(sc.loc[sc["Expert"] == x, "Cases/Day"].iloc[0]))))), 1))
            sc["_qual_num"] = sc["Expert"].apply(lambda x: round(min(100.0, max(0.0, float(_avg_q_map.get(str(x).strip().lower(), 100.0 - float(expert_quality_deductions.get(str(x).strip().lower(), 0.0)) + float(expert_bonus_qual.get(str(x).strip().lower(), 0.0)))))), 1))
        else:
            sc["_ach_num"] = (sc["Cases/Day"].apply(get_ach).astype(float) + sc["Qty Bonus"]).clip(lower=0.0).round(1)
            sc["_qual_num"] = (100.0 - sc["Expert"].apply(lambda x: float(expert_quality_deductions.get(str(x).strip().lower(), 0.0))) + sc["Qual Bonus"]).clip(lower=0.0, upper=100.0).round(1)
        sc["_inc_num"] = sc.apply(lambda row: _calc_incentive(row["_ach_num"], row["_qual_num"]), axis=1)
        _team_inc_mean_val = float(sc["_inc_num"].mean()) if not sc.empty else 0.0
        sc["% Achievement from Target"] = sc["_ach_num"].apply(lambda v: f"{float(v):.1f}%")
        sc["Service Quality"] = sc["_qual_num"].apply(lambda v: f"{float(v):.1f}%")
        sc["Prospected Incentive"] = sc["_inc_num"].apply(_egp)

        # ── DETERMINISTIC SMART RANKING SYSTEM ──
        if not sc.empty:
            _tm_sc = sc.apply(lambda r: _calc_weighted_rank_metrics(r["_ach_num"], r["_qual_num"]), axis=1)
            sc["_tier"] = [x[0] for x in _tm_sc]
            sc["_rscore"] = [x[1] for x in _tm_sc]
            sc["Rank Score"] = sc["_rscore"].apply(lambda v: f"{float(v):.1f}")
            sc["_sort_cpd"] = pd.to_numeric(sc["Cases/Day"], errors="coerce").fillna(0.0)
            sc["_sort_tix"] = pd.to_numeric(sc["Tickets Count"], errors="coerce").fillna(0).astype(int)
            sc["_sort_afr"] = pd.to_numeric(sc["_AFR_val"], errors="coerce").fillna(999999.0)
            sc["_sort_roster_ord"] = sc["Expert"].apply(lambda x: _official_rank_idx.get(str(x).strip().lower(), 999))
            if global_rank_mode == "classic":
                sc.sort_values(
                    by=["_inc_num", "_qual_num", "_ach_num", "_sort_cpd", "_sort_tix", "_sort_afr", "_sort_roster_ord", "Expert"],
                    ascending=[False, False, False, False, False, True, True, True],
                    kind="mergesort",
                    inplace=True,
                )
            else:
                sc.sort_values(
                    by=["_tier", "_rscore", "_ach_num", "_qual_num", "_sort_cpd", "_sort_tix", "_sort_afr", "_sort_roster_ord", "Expert"],
                    ascending=[True, False, False, False, False, False, True, True, True],
                    kind="mergesort",
                    inplace=True,
                )
            sc.insert(0, "Rank", [str(i) for i in range(1, len(sc) + 1)])
            sc.drop(columns=["_tier", "_rscore", "_inc_num", "_qual_num", "_ach_num", "_sort_cpd", "_sort_tix", "_sort_afr", "_sort_roster_ord", "Qty Bonus", "Qual Bonus"], inplace=True)
        else:
            sc["Rank Score"] = []
            sc.insert(0, "Rank", [])
            
        cols_sc = ["Rank"] + [col for col in sc.columns if col != "Rank"]
        sc = sc[cols_sc]
        sc, _score_parts = apply_new_rank(sc, df_sc)

        kpi_scope_df = sc[sc["Expert"] == aname] if is_exp else (sc[sc["Expert"].isin(sel_agents_t2)] if sel_agents_t2 else sc.copy())
        kpi_curr_avg_per_day = (pd.to_numeric(kpi_scope_df["Tickets Count"], errors='coerce').fillna(0).sum() + pd.to_numeric(kpi_scope_df["JHAH Requests"], errors='coerce').fillna(0).sum() + pd.to_numeric(kpi_scope_df["Support Requests"], errors='coerce').fillna(0).sum()) / pd.to_numeric(kpi_scope_df["Working Days"], errors='coerce').fillna(0).sum() if pd.to_numeric(kpi_scope_df["Working Days"], errors='coerce').fillna(0).sum() > 0 else 0
        prev_sum_wd = sum(prev_roster_counts.get(exp, {}).get("wd", 0) for exp in scope_agents)
        prev_kpi_scope_df = df_kpi_prev[df_kpi_prev["Assigned By"].str.lower().isin([a.lower() for a in scope_agents])] if scope_agents else df_kpi_prev
        prev_kpi_avg_per_day = (len(prev_kpi_scope_df) + prev_total_kpi_adj + sum(prev_out_req_dict.get(e.lower(), {}).get("JHAH", 0) for e in scope_agents) + sum(prev_out_req_dict.get(e.lower(), {}).get("Support Req", 0) for e in scope_agents)) / prev_sum_wd if prev_sum_wd > 0 else 0

        chg_kpi_total = calc_change(total_kpi, prev_kpi_total); chg_kpi_ok = kpi_ok_pct - prev_kpi_ok_pct; chg_kpi_iss = kpi_iss_pct - prev_kpi_iss_pct; chg_kpi_avg_per_day = calc_change(kpi_curr_avg_per_day, prev_kpi_avg_per_day); chg_kpi_afr = calc_change(kpi_curr_afr_val, prev_kpi_afr_val); chg_kpi_tat = calc_change(kpi_curr_tat_val, prev_kpi_tat_val)

        k1, k2, k3, k4, k5, k6 = st.columns(6)
        k1.markdown(kpi_colored("Tickets Count", f"{total_kpi:,}", "card-primary", chg_kpi_total, neutral=True), unsafe_allow_html=True)
        k2.markdown(kpi_colored("Avg Requests / Day", f"{kpi_curr_avg_per_day:.1f}", "card-neutral", chg_kpi_avg_per_day, neutral=True), unsafe_allow_html=True)
        k3.markdown(kpi_colored("Closed Completed", f"{kpi_ok:,} <span style='font-size:1.15rem; opacity:0.8;'>({kpi_ok_pct:.1f}%)</span>", "card-success", chg_kpi_ok), unsafe_allow_html=True)
        k4.markdown(kpi_colored("Closed with Issue", f"{kpi_iss:,} <span style='font-size:1.15rem; opacity:0.8;'>({kpi_iss_pct:.1f}%)</span>", "card-danger", chg_kpi_iss, inverse=True), unsafe_allow_html=True)
        k5.markdown(kpi_colored("AFR (Avg First Response)", fmt_m(kpi_curr_afr_val), "card-neutral", chg_kpi_afr, inverse=True), unsafe_allow_html=True)
        k6.markdown(kpi_colored("Avg Service (TAT)", fmt_m(kpi_curr_tat_val), "card-neutral", chg_kpi_tat, inverse=True), unsafe_allow_html=True)
        st.write("")

        # ── PERSONAL GOAL TRACKER & ZERO-ERROR STREAK (Single Expert View) ──
        if target_agent_photo and not sc.empty:
            _my_sc = sc[sc["Expert"] == target_agent_photo]
            if not _my_sc.empty:
                _mr = _my_sc.iloc[0]
                _my_wd = max(1, int(pd.to_numeric(_mr["Working Days"], errors="coerce") or 0))
                _my_cases = int(pd.to_numeric(_mr["Tickets Count"], errors="coerce") or 0) + int(pd.to_numeric(_mr["JHAH Requests"], errors="coerce") or 0) + int(pd.to_numeric(_mr["Support Requests"], errors="coerce") or 0)
                _eff_target = global_target if global_target > 0 else (mean_cases_val if mean_cases_val > 0 else 50.0)
                _needed_total = int(np.ceil(_eff_target * _my_wd))
                _rem_cases = max(0, _needed_total - _my_cases)
                try:
                    _my_ach_pct = float(str(_mr["% Achievement from Target"]).replace("%", ""))
                except Exception:
                    _my_ach_pct = 0.0
                _bar_w = min(100.0, max(0.0, _my_ach_pct))
                _my_pb_afr = "N/A"
                if not df_kpi.empty and "Date Only" in df_kpi.columns and "Response Take (min)" in df_kpi.columns:
                    _daily_afr_s = df_kpi.groupby("Date Only")["Response Take (min)"].mean().dropna()
                    if not _daily_afr_s.empty:
                        _my_pb_afr = fmt_m(_daily_afr_s.min())

                if _rem_cases > 0:
                    _goal_msg = f"🎯 إنت محقق <b>{_my_ach_pct:.1f}%</b> من التارجت — فاضلك <b>{_rem_cases:,} تيكت</b> بس عشان تقفل الـ <b>100%</b> وتوصل لأعلى حافز!"
                    _bar_grad = "linear-gradient(90deg, #2563eb, #0ea5e9)"
                else:
                    _goal_msg = f"🚀 عاش يا بطل! إنت محقق <b>{_my_ach_pct:.1f}%</b> وتخطيت تارجت الـ 100% بنجاح — كمل على نفس الأداء!"
                    _bar_grad = "linear-gradient(90deg, #10b981, #22c55e)"

                with st.container(border=True):
                    st.markdown(f"""
                    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:8px;">
                        <div style="font-size:1.0rem; font-weight:700; color:var(--ink);">{_goal_msg}</div>
                        <div style="display:flex; gap:8px; flex-wrap:wrap;">
                            <span style="background:rgba(16,185,129,0.12); color:#10b981; border:1px solid rgba(16,185,129,0.3); padding:4px 10px; border-radius:999px; font-size:0.8rem; font-weight:800;">⚡ Best Daily AFR: {_my_pb_afr}</span>
                        </div>
                    </div>
                    <div style="width:100%; height:14px; background:var(--surface-2); border-radius:999px; overflow:hidden; border:1px solid var(--line);">
                        <div style="width:{_bar_w:.1f}%; height:100%; background:{_bar_grad}; border-radius:999px; transition:width 0.4s ease;"></div>
                    </div>
                    <div style="display:flex; justify-content:space-between; font-size:0.78rem; color:var(--muted); margin-top:5px; font-weight:600;">
                        <span>Current: {_my_cases:,} cases ({_my_wd} working days)</span>
                        <span>100% Target: {_needed_total:,} cases ({_eff_target:.1f}/day)</span>
                    </div>
                    """, unsafe_allow_html=True)

        st.divider()

        team_wd = round(pd.to_numeric(sc["Working Days"], errors='coerce').mean(), 1) if not sc.empty else 0
        team_rscore = f"{pd.to_numeric(sc['Rank Score'], errors='coerce').mean():.1f}" if not sc.empty and "Rank Score" in sc.columns else "-"
        team_row = {
            "Expert": "🏆 Team AVG", "Rank": "-", "Rank Score": team_rscore, "Working Days": team_wd,
            "Tickets Count": round(pd.to_numeric(sc["Tickets Count"], errors='coerce').mean(), 1) if not sc.empty else 0,
            "Emails Count": round(pd.to_numeric(sc["Emails Count"], errors='coerce').mean(), 1) if not sc.empty else 0,
            "Reopen Rate": round(pd.to_numeric(sc["Reopen Rate"], errors='coerce').mean(), 1) if not sc.empty else 0.0,
            "JHAH Requests": round(pd.to_numeric(sc["JHAH Requests"], errors='coerce').mean(), 1) if not sc.empty else 0,
            "Support Requests": round(pd.to_numeric(sc["Support Requests"], errors='coerce').mean(), 1) if not sc.empty else 0,
            "Cases/Day": round(pd.to_numeric(sc["Cases/Day"], errors='coerce').mean(), 1) if not sc.empty else 0,
            "Bonus Score": "-",
            "Off Days": round(pd.to_numeric(sc["Off Days"], errors='coerce').mean(), 1) if not sc.empty else 0, "Annual Leaves": round(pd.to_numeric(sc["Annual Leaves"], errors='coerce').mean(), 1) if not sc.empty else 0, "Casual Leaves": round(pd.to_numeric(sc["Casual Leaves"], errors='coerce').mean(), 1) if not sc.empty else 0, "Sick Leaves": round(pd.to_numeric(sc["Sick Leaves"], errors='coerce').mean(), 1) if not sc.empty else 0,
            "% Achievement from Target": f"{sc['% Achievement from Target'].apply(lambda p: float(str(p).replace('%', '')) if pd.notnull(p) else 0.0).mean() if not sc.empty else 0:.1f}%",
            "AFR": fmt_m(df_sc["Response Take (min)"].mean() if "Response Take (min)" in df_sc.columns and not df_sc.empty else 0),
            "Service Time": fmt_m(df_sc["Request Take (min)"].mean() if "Request Take (min)" in df_sc.columns and not df_sc.empty else 0),
            "Service Quality": f"{sc['Service Quality'].apply(lambda p: float(str(p).replace('%', '')) if pd.notnull(p) else 0.0).mean() if not sc.empty else 0:.1f}%",
            "Prospected Incentive": _egp(_team_inc_mean_val) if not sc.empty else "0 EGP"
        }
        sc_final = pd.concat([pd.DataFrame([team_row]), sc], ignore_index=True)
        top_exps = sc.head(3)["Expert"].tolist() if not sc.empty else []
        gold_exp, silver_exp, bronze_exp = top_exps[0] if len(top_exps) > 0 else None, top_exps[1] if len(top_exps) > 1 else None, top_exps[2] if len(top_exps) > 2 else None

        display_df = sc_final[sc_final["Expert"].isin(["🏆 Team AVG", aname])] if is_exp else (sc_final[sc_final["Expert"].isin(["🏆 Team AVG"] + sel_agents_t2)] if sel_agents_t2 else sc_final.copy())
        
        # 🎮 Gamification Logic (Awards)
        awards_list = []
        valid_exp = display_df[display_df["Expert"] != "🏆 Team AVG"]
        if not valid_exp.empty:
            best_afr = valid_exp[valid_exp["AFR"] != "00:00:00"]["AFR"].min() if not valid_exp[valid_exp["AFR"] != "00:00:00"].empty else None
            best_tat = valid_exp[valid_exp["Service Time"] != "00:00:00"]["Service Time"].min() if not valid_exp[valid_exp["Service Time"] != "00:00:00"].empty else None
            
            try: max_qual = valid_exp["Service Quality"].apply(lambda x: float(str(x).replace('%',''))).max()
            except: max_qual = None
            
            try: 
                valid_exp["_reopen_rate"] = pd.to_numeric(valid_exp["Reopen Rate"], errors='coerce')
                min_reopen = valid_exp["_reopen_rate"].min()
            except: min_reopen = None

            for _, r in display_df.iterrows():
                if r["Expert"] == "🏆 Team AVG":
                    awards_list.append("")
                    continue
                a_str = ""
                if best_afr and r["AFR"] == best_afr: a_str += "⚡ "
                if best_tat and r["Service Time"] == best_tat: a_str += "🏎️ "
                try:
                    if max_qual and float(str(r["Service Quality"]).replace('%','')) == max_qual: a_str += "🎯 "
                except: pass
                try:
                    curr_rr = float(r["Reopen Rate"])
                    if min_reopen is not None and curr_rr == min_reopen and int(str(r.get("Tickets Count", "0")).replace(',', '')) > 10: a_str += "🛡️ "
                except: pass
                awards_list.append(a_str)
        else:
            awards_list = [""] * len(display_df)
            
        display_df.insert(1, "Awards", awards_list)

        for c in ["Working Days", "Tickets Count", "Emails Count", "Reopen Rate", "JHAH Requests", "Support Requests", "Cases/Day", "Off Days", "Annual Leaves", "Casual Leaves", "Sick Leaves", "Bonus Score"]:
            if c in display_df.columns: display_df[c] = display_df[c].apply(lambda x: "-" if x == "-" else (str(int(float(x))) if float(x).is_integer() else str(round(float(x), 1))))
        
        if "Reopen Rate" in display_df.columns:
            display_df["Reopen Rate"] = display_df["Reopen Rate"].astype(str) + "%" 
        
        # ── حساب أسهم المقارنة مع نفس الفترة الشهر السابق ──
        try:
            prev_m_from = (pd.to_datetime(d_from) - pd.DateOffset(months=1)).date()
            prev_m_to = (pd.to_datetime(d_to) - pd.DateOffset(months=1)).date()
            df_prev_m = df_raw[(df_raw["Date Only"] >= prev_m_from) & (df_raw["Date Only"] <= prev_m_to)]
            
            temp_prev_tickets = df_prev_m.groupby(df_prev_m["Assigned By"].astype(str).str.lower())["Request ID"].count().to_dict()
            
            p_qual_deduct = {}
            if not df_quality.empty:
                df_q_p = df_quality[(pd.to_datetime(df_quality['Date'], errors='coerce').dt.date >= prev_m_from) & (pd.to_datetime(df_quality['Date'], errors='coerce').dt.date <= prev_m_to)].copy()
                if not df_q_p.empty:
                    df_q_p['D'] = df_q_p['Severity'].apply(get_deduction)
                    p_qual_deduct = df_q_p.groupby(df_q_p['Expert Name'].apply(normalize_expert_name).str.lower())['D'].sum().to_dict()
            
            p_qual_bonus = {}
            if 'df_bonus_raw' in globals() and not df_bonus_raw.empty:
                df_b_p = df_bonus_raw[(pd.to_datetime(df_bonus_raw['Date'], errors='coerce').dt.date >= prev_m_from) & (pd.to_datetime(df_bonus_raw['Date'], errors='coerce').dt.date <= prev_m_to)].copy()
                if not df_b_p.empty:
                    df_b_p['B'] = pd.to_numeric(df_b_p['Bonus Score'], errors='coerce').fillna(0)
                    m = df_b_p['Bonus Category'].astype(str).str.lower().str.contains('quality|جودة|كواليت', na=False)
                    p_qual_bonus = df_b_p[m].groupby(df_b_p['Agent_Name'].astype(str).apply(normalize_expert_name).str.lower())['B'].sum().to_dict()

            def get_p_qual(e):
                return min(100.0, 100.0 - float(p_qual_deduct.get(e, 0.0)) + float(p_qual_bonus.get(e, 0.0)))

            def add_arrow(curr_str, curr_v, prev_v, is_p=False):
                if pd.isna(prev_v) or prev_v == 0 or curr_v == '-': return str(curr_str)
                diff = float(curr_v) - float(prev_v)
                if abs(diff) < 0.1: return str(curr_str)
                arr = "▲" if diff > 0 else "▼"
                sign = "+" if diff > 0 else ""
                d_str = f"{sign}{diff:.1f}%" if is_p else f"{sign}{int(diff)}"
                return f"{curr_str} {arr} ({d_str})"

            for idx, row in display_df.iterrows():
                raw_exp = str(row['Expert']).strip()
                if raw_exp == "🏆 Team AVG":
                    exps = [e.lower() for e in display_df['Expert'] if e != "🏆 Team AVG"]
                    if not exps: exps = [e.lower() for e in OFFICIAL_EXPERTS]
                    p_t = np.mean([temp_prev_tickets.get(e, 0) for e in exps])
                    p_q = np.mean([get_p_qual(e) for e in exps])
                else:
                    exp_l = raw_exp.lower()
                    p_t = temp_prev_tickets.get(exp_l, 0)
                    p_q = get_p_qual(exp_l)
                
                try: c_t = float(str(row['Tickets Count']).replace(',', ''))
                except: c_t = 0
                try: c_q = float(str(row['Service Quality']).replace('%', ''))
                except: c_q = 100

                if row['Tickets Count'] != '-':
                    display_df.at[idx, 'Tickets Count'] = add_arrow(row['Tickets Count'], c_t, p_t)
                if row['Service Quality'] != '-':
                    display_df.at[idx, 'Service Quality'] = add_arrow(row['Service Quality'], c_q, p_q, is_p=True)
        except Exception:
            pass 
        
        display_df["Expert"] = display_df["Expert"].apply(lambda v: f"🥇 {v}" if v == gold_exp else (f"🥈 {v}" if v == silver_exp else (f"🥉 {v}" if v == bronze_exp else v)))

        def style_performers(row):
            exp, styles = row["Expert"], [''] * len(row)
            if exp == "🏆 Team AVG": styles = ['background-color: #cbd5e1; font-weight: 800; color: #0f172a'] * len(row)
            elif "🥇" in exp: styles = ['background-color: #fef08a; color: #854d0e; font-weight: 800'] * len(row)
            elif "🥈" in exp: styles = ['background-color: #e2e8f0; color: #334155; font-weight: 800'] * len(row)
            elif "🥉" in exp: styles = ['background-color: #ffedd5; color: #9a3412; font-weight: 800'] * len(row)
            
            if "Prospected Incentive" in row.index and exp != "🏆 Team AVG":
                inc_val = str(row["Prospected Incentive"]).replace(',', '').replace(' EGP', '').strip()
                try:
                    inc_num = float(inc_val)
                    if inc_num < 3100:
                        styles[row.index.get_loc("Prospected Incentive")] += '; background-color: #fef2f2; color: #dc2626; font-weight: 900; border: 2px solid #fca5a5;'
                    else:
                        styles[row.index.get_loc("Prospected Incentive")] += '; background-color: #f0fdf4; color: #16a34a; font-weight: 900; border: 2px solid #86efac;'
                except: pass
                
            if "AFR" in row.index and row["AFR"] != "-":
                afr_str = str(row["AFR"]).split(" ")[0]
                try:
                    pts = afr_str.split(':')
                    mins = int(pts[0])*60 + int(pts[1]) + int(pts[2])/60.0
                    if mins <= global_sla_afr:
                        styles[row.index.get_loc("AFR")] += '; color: #16a34a; font-weight: 900;'
                    else:
                        styles[row.index.get_loc("AFR")] += '; color: #dc2626; font-weight: 900;'
                except: pass
                
            return styles

        display_df = display_df[["Expert", "Awards", "Rank", "Rank Score", "Working Days", "Tickets Count", "Emails Count", "Reopen Rate", "JHAH Requests", "Support Requests", "Cases/Day", "Bonus Score", "% Achievement from Target", "AFR", "Service Time", "Service Quality", "Prospected Incentive"]]
        
        try: 
            html_table = display_df.style.apply(style_performers, axis=1).set_properties(**{'text-align': 'center'}).set_properties(subset=['Expert'], **{'font-weight': '900', 'color': '#0f172a'}).hide(axis="index").to_html()
        except Exception: 
            try: 
                html_table = display_df.style.apply(style_performers, axis=1).set_properties(**{'text-align': 'center'}).set_properties(subset=['Expert'], **{'font-weight': '900', 'color': '#0f172a'}).hide_index().to_html()
            except Exception: 
                html_table = display_df.style.apply(style_performers, axis=1).set_properties(**{'text-align': 'center'}).set_properties(subset=['Expert'], **{'font-weight': '900', 'color': '#0f172a'}).to_html()
        
        # ── TOP 3 PODIUM WITH PHOTOS (Visible to Everyone · Numbers Private for Experts) ──
        if len(sc) >= 3:
            st.markdown("### 🏆 Top 3 Performers Podium")
            _p1, _p2, _p3 = sc.iloc[0], sc.iloc[1], sc.iloc[2]
            _pod_c1, _pod_c2, _pod_c3 = st.columns([1, 1.15, 1])

            def _podium_card(row, medal, title, border_col, bg_grad, pad_top):
                _nm = str(row["Expert"])
                _ph = _get_expert_photo(_nm)
                _fb = "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
                _can_see_nums = is_admin() or (is_exp and _nm == aname)
                if _can_see_nums:
                    _stats_html = (
                        '<div style="display:flex; justify-content:center; gap:6px; flex-wrap:wrap; margin-bottom:6px;">'
                        f'<span style="background:var(--surface); border:1px solid var(--line); padding:4px 9px; border-radius:8px; font-size:0.8rem; font-weight:700; color:var(--ink);">🎯 {row["% Achievement from Target"]}</span>'
                        f'<span style="background:var(--surface); border:1px solid var(--line); padding:4px 9px; border-radius:8px; font-size:0.8rem; font-weight:700; color:#10b981;">✅ {row["Service Quality"]}</span>'
                        '</div>'
                        f'<div style="font-size:0.82rem; color:var(--muted); font-weight:700;">{row["Cases/Day"]} Cases/Day · AFR {row["AFR"]}</div>'
                    )
                else:
                    _stats_html = (
                        '<div style="margin-top:4px;">'
                        f'<span style="background:var(--surface); border:1px solid {border_col}55; padding:4px 12px; border-radius:999px; font-size:0.78rem; font-weight:800; color:{border_col};">⭐ Top Performer</span>'
                        '</div>'
                    )
                return (
                    f'<div style="margin-top:{pad_top}px; background:{bg_grad}; border:2px solid {border_col}; border-radius:18px; padding:1.35rem 1rem; text-align:center; box-shadow:var(--shadow);">'
                    f'<div style="font-size:1.45rem; margin-bottom:8px;">{medal} <span style="font-size:0.85rem; font-weight:800; color:{border_col};">{title}</span></div>'
                    f'<img src="{html.escape(_ph)}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\'{_fb}\'" style="width:136px; height:136px; border-radius:50%; object-fit:cover; object-position:top; border:4px solid {border_col}; padding:3px; margin-bottom:12px; box-shadow:0 8px 18px -4px rgba(15,23,42,0.26);">'
                    f'<div style="font-size:1.12rem; font-weight:800; color:var(--ink); margin-bottom:8px;">{html.escape(_nm)}</div>'
                    f'{_stats_html}'
                    '</div>'
                )

            with _pod_c1:
                st.markdown(_podium_card(_p2, "🥈", "2ND PLACE", "#94a3b8", "var(--surface)", 22), unsafe_allow_html=True)
            with _pod_c2:
                st.markdown(_podium_card(_p1, "🥇", "1ST PLACE · CHAMPION", "#f59e0b", "linear-gradient(180deg, rgba(245,158,11,0.12) 0%, var(--surface) 100%)", 0), unsafe_allow_html=True)
            with _pod_c3:
                st.markdown(_podium_card(_p3, "🥉", "3RD PLACE", "#d97706", "var(--surface)", 32), unsafe_allow_html=True)
            st.write("")

        st.markdown("### 📊 Expert Performance Scorecard Dashboard")
        if global_rank_mode != "classic":
            _gate_txt = (f"<b>شرط التوب 4:</b> إنجاز <span dir='ltr'>≥{global_ach_gate:g}%</span> من التارجت "
                         "(⚠️ في تفاصيل السكور لمن هو أقل). ") if global_ach_gate > 0 else ""
            st.markdown(f"<div dir='rtl' style='text-align:right; font-size:0.85rem; opacity:0.85; line-height:1.9; margin:4px 0 10px;'>🎯 <b>نظام الترتيب:</b> الجودة <span dir='ltr'>35</span> · عدد الحالات <span dir='ltr'>30</span> (وبونص لحد <span dir='ltr'>10</span> عند تخطي التارجت بجودة <span dir='ltr'>≥97%</span>) · سرعة الرد <span dir='ltr'>20</span> (مقابل مستهدف تحدده من <span dir='ltr' style='white-space:nowrap'>Manual Overrides</span>) · التصعيد <span dir='ltr'>15</span>. {_gate_txt}الحافز المالي مستقل عن الترتيب.</div>", unsafe_allow_html=True)
        st.info("🏆 **دليل الأوسمة (Awards):** &nbsp; ⚡ **صاروخ الاستجابة** (أقل AFR) &nbsp;|&nbsp; 🏎️ **أسرع إغلاق** (أقل TAT) &nbsp;|&nbsp; 🎯 **بطل الجودة** (أعلى Service Quality) &nbsp;|&nbsp; 🛡️ **درع الحماية** (أقل نسبة إرجاع Reopen).")
        st.markdown(f'<div class="scorecard-container">{html_table}</div>', unsafe_allow_html=True)
        if not _score_parts.empty:
            _sp_view = _score_parts
            if is_exp: _sp_view = _score_parts[_score_parts["Expert"] == aname]
            elif sel_agents_t2: _sp_view = _score_parts[_score_parts["Expert"].isin(sel_agents_t2)]
            st.markdown("### 🏅 تفاصيل السكور")
            st.markdown(_render_score_table_html(_sp_view), unsafe_allow_html=True)

        if is_admin() and not sc.empty:
            st.divider()
            st.markdown("#### 📲 رسالة الواتساب الأسبوعية (أبطال الفترة)")
            _wa_medals = ["🥇", "🥈", "🥉"]
            _wa_top = [f"{_wa_medals[i]} {n}" for i, n in enumerate(sc.head(3)["Expert"].tolist())]
            _wa_default = f"🏆 أبطال الفترة ({d_from} → {d_to})\n\n" + "\n".join(_wa_top) + "\n\nتسلم إيديكم يا أبطال، ومكملين بنفس الروح 💪"
            _wa_msg = st.text_area("نص الرسالة (عدّله لو حبيت قبل الإرسال)", value=_wa_default, height=170, key=f"wa_weekly_msg_{d_from}_{d_to}")
            st.markdown(f'<a href="https://wa.me/?text={urllib.parse.quote(_wa_msg)}" target="_blank" style="display:block; padding:0.55rem 1rem; background-color:#16a34a; color:#ffffff; text-decoration:none; border-radius:10px; font-weight:700; font-size:0.92rem; text-align:center;">📲 افتح واتساب واختار الجروب وابعت</a>', unsafe_allow_html=True)
            st.caption("💡 اختار الفترة من الشريط الجانبي (مثلاً آخر 7 أيام) قبل ما تفتح الرسالة، وهتتحدّث لوحدها.")
        st.divider()

        st.markdown("### 🔍 Quality Issues Log (Current Period)")
        if not df_q_filtered.empty:
            q_view = df_q_filtered[df_q_filtered['Display_Expert'] == aname].copy() if is_exp else (df_q_filtered[df_q_filtered['Display_Expert'].isin([x for x in OFFICIAL_EXPERTS if x in sel_agents_t2])] if sel_agents_t2 else df_q_filtered.copy())
            if q_view.empty: st.success("🎉 No quality issues recorded for the selected expert(s) in this period!")
            else:
                disp_q = q_view[['Date', 'Expert Name', 'Ticket ID', 'Severity', 'Reason', 'Deduction']].copy().rename(columns={'Deduction': 'Deduction (%)'})
                disp_q['Deduction (%)'] = disp_q['Deduction (%)'].apply(lambda x: f"-{x}%")
                disp_q['Severity'] = disp_q['Severity'].apply(lambda s: {'critical':'🔴 Critical','major':'🟠 Major','medium':'🟠 Medium','minor':'🔵 Minor'}.get(str(s).strip().lower(), s))
                def style_q(row):
                    sev, styles = str(row['Severity']).lower(), ['background-color: #ffffff; color: #1e293b; font-weight: 600'] * len(row)
                    for i, col in enumerate(row.index):
                        if col in ['Severity', 'Deduction (%)']: 
                            if 'critical' in sev: styles[i] = 'background-color: #fef2f2; color: #7f1d1d; font-weight: 900;'
                            elif 'major' in sev: styles[i] = 'background-color: #fee2e2; color: #b91c1c; font-weight: 900;'
                            elif 'medium' in sev: styles[i] = 'background-color: #ffedd5; color: #c2410c; font-weight: 900;'
                            elif 'minor' in sev: styles[i] = 'background-color: #dbeafe; color: #1d4ed8; font-weight: 900;'
                    return styles
                
                styled_q = disp_q.style.apply(style_q, axis=1).set_properties(**{"text-align": "center"})
                try: 
                    html_q_table = styled_q.hide(axis="index").to_html()
                except Exception: 
                    try: 
                        html_q_table = styled_q.hide_index().to_html()
                    except Exception: 
                        html_q_table = styled_q.to_html()
                    
                st.markdown(f'<div class="scorecard-container">{html_q_table}</div>', unsafe_allow_html=True)
        else: st.info("No quality issues logged in the system for this specific period.")
        
        if is_admin():
            st.divider(); st.markdown("#### 📥 Export Team Performance Report")
            csv_sc = display_df.copy(); csv_sc["Expert"] = csv_sc["Expert"].apply(lambda x: re.sub(r'^[🥇🥈🥉]\s*', '', str(x)))
            st.download_button("📥 Download Team Scorecard (CSV)", csv_sc.to_csv(index=False).encode('utf-8-sig'), f"Team_Scorecard_{d_from}_to_{d_to}.csv", "text/csv", use_container_width=True)
            
            st.divider(); st.markdown("#### ✉️ Automated Performance Reports")
            st.info("💡 يمكنك إرسال التقرير فوراً للإيميل الشخصي للموظف بدلاً من فتحه كمسودة.")
            
            c_mail1, c_mail2 = st.columns([2, 1])
            with c_mail1:
                sel_email_agent = st.selectbox("Select Agent for Report", [x for x in sc_final["Expert"] if "🏆 Team AVG" not in x])
            
            if sel_email_agent:
                clean_agent_name = re.sub(r'^[🥇🥈🥉]\s*', '', str(sel_email_agent))
                arow, trow = sc_final[sc_final["Expert"] == sel_email_agent].iloc[0], sc_final[sc_final["Expert"] == "🏆 Team AVG"].iloc[0]
                
                rank_str = str(arow.get('Rank', '-'))
                rank_badge = "🥇 1st Place" if rank_str == "1" else ("🥈 2nd Place" if rank_str == "2" else ("🥉 3rd Place" if rank_str == "3" else f"#{rank_str} Place"))
                rank_msg = f"<br><br>🏆 <b>Team Ranking:</b> I am proud to share that you have successfully secured <b>{rank_badge}</b> in the overall team leaderboard this period! 🌟"

                # Get the logged-in admin's info for the signature
                admin_name = cur_user().get("display_name", "Team Leader")
                admin_email = cur_user().get("personal_email", "")

                email_html_table = f"""
                <table style="width:100%; border-collapse: collapse; margin: 20px 0; font-family: Arial, sans-serif; font-size: 13px; border: 1px solid #e2e8f0; text-align:center;">
                    <thead>
                        <tr style="background-color: #f8fafc; color: #0f172a; border-bottom: 2px solid #cbd5e1;">
                            <th style="padding: 10px; text-align: left;">Metric</th>
                            <th style="padding: 10px;">Rank</th>
                            <th style="padding: 10px;">Tickets</th>
                            <th style="padding: 10px;">Emails</th>
                            <th style="padding: 10px;">Cases/Day</th>
                            <th style="padding: 10px;">Bonus</th>
                            <th style="padding: 10px;">Achievement</th>
                            <th style="padding: 10px;">Quality</th>
                            <th style="padding: 10px;">Incentive</th>
                        </tr>
                    </thead>
                    <tbody>
                        <tr>
                            <td style="padding: 10px; text-align: left; font-weight: bold;">Your Score 👤</td>
                            <td style="padding: 10px; color:#2563eb; font-weight:bold;">#{rank_str}</td>
                            <td style="padding: 10px;">{arow['Tickets Count']}</td>
                            <td style="padding: 10px; font-weight:bold; color:#0ea5e9;">{arow['Emails Count']}</td>
                            <td style="padding: 10px;">{arow['Cases/Day']}</td>
                            <td style="padding: 10px;">{arow['Bonus Score']}</td>
                            <td style="padding: 10px;">{arow['% Achievement from Target']}</td>
                            <td style="padding: 10px;">{arow['Service Quality']}</td>
                            <td style="padding: 10px; color: #16a34a; font-weight: bold;">{arow['Prospected Incentive']}</td>
                        </tr>
                        <tr style="background-color: #fcfcfc; color: #475569;">
                            <td style="padding: 10px; text-align: left; font-weight: bold;">Team Avg 🏆</td>
                            <td style="padding: 10px;">-</td>
                            <td style="padding: 10px;">{int(trow['Tickets Count'])}</td>
                            <td style="padding: 10px;">{int(trow['Emails Count'])}</td>
                            <td style="padding: 10px;">{trow['Cases/Day']}</td>
                            <td style="padding: 10px;">-</td>
                            <td style="padding: 10px;">{trow['% Achievement from Target']}</td>
                            <td style="padding: 10px;">{trow['Service Quality']}</td>
                            <td style="padding: 10px;">3,100 EGP</td>
                        </tr>
                    </tbody>
                </table>
                """
                st.markdown("##### 📝 Email Preview")
                st.markdown(f"<div style='background:#ffffff; padding:2rem; border-radius:12px; border:1px solid #cbd5e1; font-size:1.1rem; color:#334155;'>Dear **{clean_agent_name}**,<br><br>As we review the performance for the period from **{d_from}** to **{d_to}**, I wanted to share your metrics and highlight your contributions.{rank_msg}<br>{email_html_table}<br>Thank you for your hard work!<br><br>Best regards,<br><b>{admin_name}</b><br>Team Leader</div>", unsafe_allow_html=True)
                
                subj = f"Your Performance Review ({d_from} to {d_to}) - {clean_agent_name}"
                safe_subj = urllib.parse.quote(subj)
                
                target_agent_email = ""
                for un, udata in st.session_state.db_users.items():
                    if udata.get("display_name") == clean_agent_name or udata.get("agent_name") == clean_agent_name:
                        target_agent_email = udata.get("personal_email", "")
                        break
                        
                mail_link = f"https://mail.google.com/mail/?view=cm&fs=1&to={target_agent_email}&su={safe_subj}"
                target_agent_email = ""
                for un, udata in st.session_state.db_users.items():
                    if udata.get("display_name") == clean_agent_name or udata.get("agent_name") == clean_agent_name:
                        target_agent_email = udata.get("personal_email", "")
                        break
                        
                with c_mail2:
                    st.write("")
                    st.write("")
                    if not target_agent_email:
                        st.warning("⚠️ No email found for this agent.")
                    else:
                        if st.button("🚀 Send Automated Report", use_container_width=True, type="primary"):
                            with st.spinner("Sending Email..."):
                                success = send_performance_email(target_agent_email, clean_agent_name, email_html_table, f"{d_from} to {d_to}", admin_name)
                                if success:
                                    st.success("✅ Email Sent Successfully!")
                                else:
                                    st.error("❌ Failed to send email. Check SMTP settings.")
                
                st.markdown(f'<a href="{mail_link}" target="_blank" style="display:block; padding:0.5rem 1rem; background-color:#f1f5f9; color:#475569; text-decoration:none; border-radius:8px; font-weight:700; font-size:1rem; width:100%; text-align:center; border: 1px solid #cbd5e1; margin-top: 5px;">🌐 Open Draft in Gmail Instead</a>', unsafe_allow_html=True)

# ── TAB 3 — Manual Overrides (Admin Only) ─────────────────────────────────────────
if "✏️ Manual Overrides" in tabs_list:
    with tabs[tabs_list.index("✏️ Manual Overrides")]:
        st.markdown("### 🎯 Global Targets & SLAs")
        with st.form("global_target_form"):
            c1, c2, c3 = st.columns([1, 1, 1.6])
            with c1: new_target = st.number_input("Daily Target (Cases/Day)", value=int(global_target), step=1, min_value=0)
            with c2: new_sla = st.number_input("SLA Target for AFR (Minutes)", value=float(global_sla_afr), step=1.0, min_value=1.0)
            with c3:
                _rm_opts = ["weighted", "classic"]
                _rm_labels = {
                    "weighted": "🌍 كاونت + جودة مع بوابة (50% جودة + 50% كاونت)",
                    "classic": "💰 كلاسيكي بالحافز (Incentive ثم الجودة ثم الكاونت)"
                }
                new_rank_mode = st.selectbox(
                    "Ranking System Mode",
                    _rm_opts,
                    index=0 if global_rank_mode != "classic" else 1,
                    format_func=lambda k: _rm_labels[k]
                )
            new_resp_target = st.number_input("Response Target (% of cases answered within SLA minutes)", value=float(global_resp_target), step=5.0, min_value=1.0, max_value=100.0)
            new_ach_gate = st.number_input("Min Achievement % to enter Top 4 (0 = off)", value=float(global_ach_gate), step=5.0, min_value=0.0, max_value=100.0)
            if st.form_submit_button("💾 Save Global Parameters", use_container_width=True):
                if "GLOBAL_SETTINGS" not in overrides(): overrides()["GLOBAL_SETTINGS"] = {}
                overrides()["GLOBAL_SETTINGS"]["GLOBAL_TARGET"] = new_target
                overrides()["GLOBAL_SETTINGS"]["SLA_AFR"] = new_sla
                overrides()["GLOBAL_SETTINGS"]["RESP_TARGET"] = new_resp_target
                overrides()["GLOBAL_SETTINGS"]["ACH_GATE"] = new_ach_gate
                overrides()["GLOBAL_SETTINGS"]["RANK_MODE"] = new_rank_mode
                if _save_store(): st.success("✅ Saved Successfully!"); st.rerun()

        st.divider()
        st.markdown("### 🤫 Secret Agent Ticket Adjustments (Daily Tasks)")
        st.info("💡 استخدم هذه الأداة لتعويض موظف بحالات افتراضية إذا قضى جزء من يومه في مهام أخرى (تاسكات)، أو لخصم حالات. التعديلات ترتبط بيوم محدد وسيتم تجميعها تلقائياً حسب الفلتر الزمني.")
        with st.form("secret_adj_form"):
            c_adj1, c_adj2, c_adj3 = st.columns(3)
            with c_adj1: adj_date = st.date_input("تاريخ التاسك", value=pd.to_datetime(d_to))
            with c_adj2: adj_agent = st.selectbox("الموظف", OFFICIAL_EXPERTS)
            with c_adj3: adj_val = st.number_input("عدد الحالات (+ إضافة / - خصم)", value=0, step=1)
            
            if st.form_submit_button("💾 تسجيل الحالات للموظف", use_container_width=True):
                adj_d_str = adj_date.strftime("%Y-%m-%d")
                if "daily_adjustments" not in overrides(): overrides()["daily_adjustments"] = {}
                if adj_d_str not in overrides()["daily_adjustments"]: overrides()["daily_adjustments"][adj_d_str] = {}
                current_adj = overrides()["daily_adjustments"][adj_d_str].get(adj_agent, 0)
                overrides()["daily_adjustments"][adj_d_str][adj_agent] = current_adj + adj_val
                _save_store()
                st.success(f"✅ تم إضافة {adj_val} حالة للزميل {adj_agent} في يوم {adj_d_str} بنجاح!"); st.rerun()
                
        if "daily_adjustments" in overrides() and overrides()["daily_adjustments"]:
            with st.expander("🔍 سجل التعديلات اليدوية (حسب الأيام)"):
                adj_data = []
                for dt, adjs in overrides()["daily_adjustments"].items():
                    for ag, v in adjs.items():
                        if v != 0: adj_data.append({"التاريخ": dt, "الموظف": ag, "الحالات المضافة/المخصومة": v})
                if adj_data:
                    st.dataframe(pd.DataFrame(adj_data), hide_index=True, use_container_width=True)
                if st.button("🗑️ مسح كل التعديلات اليدوية المسجلة"):
                    overrides()["daily_adjustments"] = {}
                    _save_store(); st.rerun()

# ── TAB 4 — Team Profiles (Admin & Expert) ────────────────────────────────────────
if "🧑‍🤝‍🧑 Team Profiles" in tabs_list:
    with tabs[tabs_list.index("🧑‍🤝‍🧑 Team Profiles")]:
        st.markdown("### 🧑‍🤝‍🧑 Approvals Team Profiles")
        _my_u = cur_user()
        _fb_tp = "https://cdn-icons-png.flaticon.com/512/3135/3135715.png"
        _my_ph_cur = _my_u.get("photo", "") or _fb_tp

        with st.container(border=True):
            st.markdown("#### 👤 ملفي الشخصي وتحديث بياناتي وإيميلي وصورتي (My Profile, Email & Photo)")
            _mp1, _mp2 = st.columns([1, 3])
            with _mp1:
                st.markdown(f'<img src="{html.escape(_my_ph_cur)}" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\'{_fb_tp}\'" style="width:96px; height:96px; border-radius:50%; object-fit:cover; object-position:top; border:3px solid #2563eb; margin-top:6px;">', unsafe_allow_html=True)
                _my_up_ph = st.file_uploader("📷 اختر صورتك (JPG / PNG)", type=["jpg", "jpeg", "png", "webp"], key="self_up_ph_tp")
                if _my_up_ph is not None:
                    if st.button("💾 حفظ الصورة الشخصية", key="btn_self_ph_tp", use_container_width=True):
                        _b64_self = encode_profile_photo_b64(_my_up_ph)
                        if update_sheet_user_photo(me(), _b64_self):
                            st.success("✅ تم تحديث صورتك بنجاح!"); time.sleep(1); st.cache_data.clear(); st.rerun()
            with _mp2:
                with st.form("tp_self_details_form"):
                    _f_c1, _f_c2 = st.columns(2)
                    with _f_c1:
                        _tp_grad = st.text_input("🎓 Graduation Year", value=format_sheet_date_val(_my_u.get("grad_year", "")))
                        _tp_jcc = st.text_input("🏢 Joined CC", value=format_sheet_date_val(_my_u.get("join_cc", "")))
                    with _f_c2:
                        _tp_jtm = st.text_input("🚀 Joined Team", value=format_sheet_date_val(_my_u.get("join_team", "")))
                        _tp_email = st.text_input("📧 Email", value=str(_my_u.get("personal_email", "")))
                    _tp_bio = st.text_input("✍️ Bio / Quote", value=str(_my_u.get("bio", "")))
                    if st.form_submit_button("💾 حفظ بياناتي وإيميلي", use_container_width=True):
                        _updated_self = {
                            "photo": _my_u.get("photo", ""),
                            "grad_year": _tp_grad.strip(),
                            "join_cc": _tp_jcc.strip(),
                            "join_team": _tp_jtm.strip(),
                            "bio": _tp_bio.strip(),
                            "personal_email": _tp_email.strip()
                        }
                        update_sheet_profile(me(), _updated_self)
                        st.success("✅ تم حفظ بياناتك وإيميلك بنجاح!"); time.sleep(1); st.cache_data.clear(); st.rerun()

        st.write("")
        team_members = [(uid, u) for uid, u in st.session_state.db_users.items() if u["role"] in ["expert", "admin", "supervisor"]]
        cols = st.columns(3)
        for i, (uid, member) in enumerate(team_members):
            photo_url = member.get("photo", "") or "https://cdn-icons-png.flaticon.com/512/3135/3135715.png" 
            r_badge = "👑 ADMIN" if member['role'] == 'admin' else ("👁️ SUPERVISOR" if member['role'] == 'supervisor' else "⭐ EXPERT")
            safe_dn = html.escape(str(member.get('display_name', 'Unknown')))
            safe_uid = html.escape(str(uid))
            safe_role_lbl = html.escape(str(member.get('role', 'expert')).upper())
            safe_agent_lbl = html.escape(str(member.get('agent_name') or member.get('display_name') or '–'))
            def _safe_short_field(val, fallback, max_len=90):
                s = format_sheet_date_val(val).strip()
                if not s or s.lower() in ("nan", "none") or s.startswith("data:image") or len(s) > max_len:
                    return fallback
                return html.escape(s)

            safe_grad = _safe_short_field(member.get('grad_year'), 'N/A', 40)
            safe_jc = _safe_short_field(member.get('join_cc'), 'N/A', 40)
            safe_jt = _safe_short_field(member.get('join_team'), 'N/A', 40)
            safe_email = _safe_short_field(member.get('personal_email'), 'N/A', 120)
            safe_bio = _safe_short_field(member.get('bio'), 'لا توجد نبذة شخصية.', 180)
            safe_photo = html.escape(str(photo_url))
            card_html = f"""
            <div class="profile-card">
                <img src="{safe_photo}" class="profile-img" referrerpolicy="no-referrer" onerror="this.onerror=null;this.src=\'https://cdn-icons-png.flaticon.com/512/3135/3135715.png\'">
                <div class="profile-name">{safe_dn}</div>
                <div class="profile-role">{r_badge} · ID: {safe_uid}</div>
                <div class="profile-detail"><span>🪪 Role</span> <b>{safe_role_lbl}</b></div>
                <div class="profile-detail"><span>🧑‍💼 Agent Key</span> <b>{safe_agent_lbl}</b></div>
                <div class="profile-detail"><span>📧 Email</span> <b>{safe_email}</b></div>
                <div class="profile-detail"><span>🎓 Graduation</span> <b>{safe_grad}</b></div>
                <div class="profile-detail"><span>🏢 Joined CC</span> <b>{safe_jc}</b></div>
                <div class="profile-detail"><span>🚀 Joined Team</span> <b>{safe_jt}</b></div>
                <div class="profile-bio">"{safe_bio}"</div>
            </div>
            """
            cols[i % 3].markdown(card_html, unsafe_allow_html=True)


# ── TAB 5 — Great Achievements (Admin & Expert) ────────────────────────────────────────
if "🌟 Great Achievements" in tabs_list:
    achiev_tab_idx = tabs_list.index("🌟 Great Achievements")
    with tabs[achiev_tab_idx]:
        st.markdown("### 🌟 حائط الإنجازات (Wall of Fame)")
        st.markdown("هنا بنسجل كل المشاكل المعقدة اللي اتحلت بشكل جذري والأفكار اللي طورت الشغل، عشان نفضل فاكرين ومقدرين مجهود التيم 👏")
        st.divider()
        
        if 'df_achievements' in globals() and not df_achievements.empty:
            if 'Date' in df_achievements.columns:
                df_achievements['Parsed_Date'] = pd.to_datetime(df_achievements['Date'], errors='coerce')
                df_achievements = df_achievements.sort_values(by='Parsed_Date', ascending=False).fillna("")
            
            for _, row in df_achievements.iterrows():
                title = row.get("Title", "إنجاز جديد") if "Title" in df_achievements.columns else "إنجاز بدون عنوان"
                date_str = row.get("Date", "") if "Date" in df_achievements.columns else ""
                expert = row.get("Expert Name", "") if "Expert Name" in df_achievements.columns else ""
                desc = row.get("Description", "") if "Description" in df_achievements.columns else ""
                link = row.get("Link", "") if "Link" in df_achievements.columns else ""
                
                link_html = f'<a href="{link}" target="_blank" style="background:#2563eb; color:white; padding:8px 16px; border-radius:6px; text-decoration:none; font-weight:bold; font-size:0.9rem; display:inline-block; margin-top:10px;">🔗 عرض التفاصيل</a>' if str(link).strip() and str(link).strip() != "nan" else ""
                exp_html = f'<span style="color:#0ea5e9; font-weight:bold; margin-left:15px;">👤 {expert}</span>' if str(expert).strip() and str(expert).strip() != "nan" else ""
                date_html = f'<span style="color:#64748b; font-size:0.9rem;">📅 {date_str}</span>' if str(date_str).strip() and str(date_str).strip() != "nan" else ""
                
                card = f"""
                <div dir="auto" style="background: linear-gradient(135deg, #ffffff 0%, #f8fafc 100%); border-right: 5px solid #f59e0b; padding: 20px; border-radius: 12px; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1), 0 2px 4px -1px rgba(0,0,0,0.06); margin-bottom: 1.5rem; transition: transform 0.2s;">
                    <h3 style="margin-top:0; margin-bottom: 8px; color:#0f172a; font-size:1.4rem;">🚀 {title}</h3>
                    <div style="margin-bottom: 12px;">{date_html} {exp_html}</div>
                    <p style="color:#334155; font-size:1.05rem; line-height:1.5;">{desc}</p>
                    {link_html}
                </div>
                """
                st.markdown(card, unsafe_allow_html=True)
        else:
            st.info("لم يتم تسجيل أي إنجازات حتى الآن. تأكد من وجود شيت 'Achievements' في جوجل شيتس لتظهر هنا!")



# ── TAB 6 — Period Comparison ────────────────────────────────────────
if "⚖️ Period Comparison" in tabs_list:
    comp_tab_idx = tabs_list.index("⚖️ Period Comparison")
    with tabs[comp_tab_idx]:
        st.markdown("### ⚖️ Period-over-Period (PoP) Comparison")
        st.markdown("قارن أداء الفريق بين فترتين زمنيتين مختلفتين لمعرفة معدلات التطور وتغيرات حجم العمل.")
        st.divider()
        
        col_p1, col_p2 = st.columns(2)
        with col_p1:
            st.info("📅 الفترة الأولى (فترة الأساس)")
            p1_dates = st.date_input("حدد الفترة الأولى", value=(d_from - timedelta(days=30), d_from - timedelta(days=1)), key="p1_dates")
        with col_p2:
            st.success("📅 الفترة الثانية (فترة المقارنة)")
            p2_dates = st.date_input("حدد الفترة الثانية", value=(d_from, d_to), key="p2_dates")
            
        if isinstance(p1_dates, (list, tuple)) and len(p1_dates) == 2 and isinstance(p2_dates, (list, tuple)) and len(p2_dates) == 2:
            p1_from, p1_to = p1_dates
            p2_from, p2_to = p2_dates
            
            df_pc = _with_archive(df_raw, min(p1_from, p2_from), max(p1_to, p2_to))
            df_p1 = df_pc[(df_pc["Date Only"] >= p1_from) & (df_pc["Date Only"] <= p1_to)].copy()
            df_p2 = df_pc[(df_pc["Date Only"] >= p2_from) & (df_pc["Date Only"] <= p2_to)].copy()
            
            if sel_hic:
                df_p1 = df_p1[df_p1["HIC"].isin(sel_hic)]
                df_p2 = df_p2[df_p2["HIC"].isin(sel_hic)]
            if sel_req_type:
                df_p1 = df_p1[df_p1["Request Type"].isin(sel_req_type)]
                df_p2 = df_p2[df_p2["Request Type"].isin(sel_req_type)]
                
            days_p1 = max(1, (p1_to - p1_from).days + 1)
            days_p2 = max(1, (p2_to - p2_from).days + 1)
            
            p1_total = len(df_p1); p2_total = len(df_p2)
            p1_avg = p1_total / days_p1; p2_avg = p2_total / days_p2
            p1_afr = df_p1["Response Take (min)"].mean() if not df_p1.empty and "Response Take (min)" in df_p1.columns else 0
            p2_afr = df_p2["Response Take (min)"].mean() if not df_p2.empty and "Response Take (min)" in df_p2.columns else 0
            p1_tat = df_p1["Request Take (min)"].mean() if not df_p1.empty and "Request Take (min)" in df_p1.columns else 0
            p2_tat = df_p2["Request Take (min)"].mean() if not df_p2.empty and "Request Take (min)" in df_p2.columns else 0
            
            st.markdown("<br>#### 📊 ملخص مقارنة الأداء (الفترة 2 مقارنة بـ الفترة 1)", unsafe_allow_html=True)
            
            def dual_kpi(label, v1, v2, is_time=False, inverse=False):
                val1_str = fmt_m(v1) if is_time else (f"{v1:.1f}" if isinstance(v1, float) else f"{v1:,}")
                val2_str = fmt_m(v2) if is_time else (f"{v2:.1f}" if isinstance(v2, float) else f"{v2:,}")
                chg = calc_change(v2, v1)
                
                if pd.isna(chg):
                    badge_html = f'<div style="display:inline-block; font-size: 0.95rem; padding: 4px 12px; border-radius: 12px; font-weight: 800; color: #94a3b8; background-color: #f1f5f9; border: 1px solid #cbd5e1;">N/A</div>'
                else:
                    if chg > 0: arrow, color = "▲", ("#dc2626" if inverse else "#16a34a")
                    elif chg < 0: arrow, color = "▼", ("#16a34a" if inverse else "#dc2626")
                    else: arrow, color = "−", "#94a3b8"
                    bg_color = color + "15"
                    badge_html = f'<div style="display:inline-block; font-size: 0.95rem; padding: 4px 12px; border-radius: 12px; font-weight: 800; color: {color}; background-color: {bg_color}; border: 1px solid {color}40;">{arrow} {abs(chg):.1f}%</div>'
                
                return f'''
                <div style="background:#ffffff; border:1px solid #e2e8f0; border-radius:12px; padding:1.2rem; text-align:center; box-shadow:0 2px 4px rgba(0,0,0,0.02); position:relative; margin-bottom: 15px;">
                    <div style="font-size:1.05rem; color:#64748b; font-weight:800; margin-bottom:12px;">{label}</div>
                    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:15px; padding: 0 10px;">
                        <div style="text-align:center;">
                            <div style="font-size:0.8rem; color:#94a3b8; font-weight:bold; margin-bottom:4px;">الفترة 1</div>
                            <div style="font-size:1.45rem; font-weight:800; color:#475569;">{val1_str}</div>
                        </div>
                        <div style="font-size:1.6rem; color:#cbd5e1; font-weight:bold;">➔</div>
                        <div style="text-align:center;">
                            <div style="font-size:0.8rem; color:#2563eb; font-weight:bold; margin-bottom:4px;">الفترة 2</div>
                            <div style="font-size:1.6rem; font-weight:900; color:#0f172a;">{val2_str}</div>
                        </div>
                    </div>
                    {badge_html}
                </div>
                '''
                
            cc1, cc2, cc3, cc4 = st.columns(4)
            cc1.markdown(dual_kpi("إجمالي التيكتات", p1_total, p2_total), unsafe_allow_html=True)
            cc2.markdown(dual_kpi("المتوسط اليومي", p1_avg, p2_avg), unsafe_allow_html=True)
            cc3.markdown(dual_kpi("AFR (متوسط سرعة الرد)", p1_afr, p2_afr, is_time=True, inverse=True), unsafe_allow_html=True)
            cc4.markdown(dual_kpi("TAT (متوسط سرعة الحل)", p1_tat, p2_tat, is_time=True, inverse=True), unsafe_allow_html=True)
            
            st.divider()
            st.markdown("#### 📈 مقارنة أنواع الطلبات بين الفترتين")
            
            p1_counts = df_p1['Request Type'].value_counts().reset_index()
            p1_counts.columns = ['Request Type', 'Volume']
            p1_counts['Period'] = 'الفترة الأولى'
            
            p2_counts = df_p2['Request Type'].value_counts().reset_index()
            p2_counts.columns = ['Request Type', 'Volume']
            p2_counts['Period'] = 'الفترة الثانية'
            
            comp_df = pd.concat([p1_counts, p2_counts], ignore_index=True)
            
            if not comp_df.empty:
                fig_comp = px.bar(comp_df, x="Request Type", y="Volume", color="Period", barmode="group", 
                                  color_discrete_sequence=["#94a3b8", "#2563eb"])
                fig_comp.update_traces(texttemplate='%{y}', textposition='outside')
                fig_comp.update_layout(**THEME, 
                                       margin=dict(l=10, r=10, t=30, b=10), height=450, 
                                       legend_title_text="الفترة الزمنية", xaxis_title="", yaxis_title="حجم الطلبات")
                st.plotly_chart(fig_comp, use_container_width=True)
            else:
                st.info("لا توجد بيانات متاحة للمقارنة في هذه الفترات.")
        else:
            st.warning("رجاءً تأكد من اختيار فترة زمنية صحيحة (تاريخ بداية ونهاية) لكل من الفترتين.")

# ── TAB 7 — Motivation & Daily Emails (Admin Only) ────────────────────────────────────────
if "✉️ Motivation & Daily Emails" in tabs_list:
    mot_idx = tabs_list.index("✉️ Motivation & Daily Emails")
    with tabs[mot_idx]:
        st.markdown("### ✉️ إرسال إيميلات الشكر والتحفيز اليومية للتيم")
        st.markdown("ابعث رسالة شكر فردية لزميل متميز على أدائه أو سرعته أو جودته، أو ابعت ملخص تحفيزي يومي للتيم بالكامل بناءً على بيانات الفترة المختارة.")
        st.divider()

        _admin_sender_name = cur_user().get("display_name", "Team Leader")
        _has_smtp = ("smtp" in st.secrets and "email" in st.secrets["smtp"] and "password" in st.secrets["smtp"])
        if not _has_smtp:
            st.warning("⚠️ إعدادات SMTP غير مفعلة في `st.secrets`؛ يمكنك استخدام زر فتح المسودة في Gmail أو تفعيل `smtp.email` و`smtp.password` للإرسال المباشر من الداشبورد.")

        _email_members = []
        for _un, _ud in st.session_state.db_users.items():
            _pe = str(_ud.get("personal_email", "")).strip()
            if _pe and _ud.get("role") in ["expert", "supervisor", "admin"]:
                _email_members.append({
                    "username": _un,
                    "display_name": str(_ud.get("display_name", _un)).strip(),
                    "agent_name": str(_ud.get("agent_name") or _ud.get("display_name") or _un).strip(),
                    "email": _pe
                })

        _mot_t1, _mot_t2 = st.tabs(["🌟 رسالة شكر وتحفيز فردية", "📣 إيميل تحفيزي يومي للتيم"])

        with _mot_t1:
            if not _email_members:
                st.info("لا يوجد أعضاء مسجل لهم بريد إلكتروني (`personal_email`) في شيت Users حتى الآن.")
            else:
                _name_to_member = {f"{m['display_name']} ({m['email']})": m for m in _email_members}
                _sel_m_label = st.selectbox("اختر الزميل", list(_name_to_member.keys()), key="mot_single_member")
                _sel_m = _name_to_member[_sel_m_label]

                _m_stats_dict = {}
                _m_stats_line = ""
                if "sc" in locals() and not sc.empty:
                    _norm_m_agent = normalize_expert_name(_sel_m["agent_name"])
                    _m_row_df = sc[sc["Expert"] == _norm_m_agent]
                    if not _m_row_df.empty:
                        _mr = _m_row_df.iloc[0]
                        _m_stats_dict = {
                            "الترتيب": f"#{_mr['Rank']}",
                            "Cases/Day": f"{_mr['Cases/Day']}",
                            "الإنجاز": f"{_mr['% Achievement from Target']}",
                            "الجودة": f"{_mr['Service Quality']}",
                            "AFR": f"{_mr['AFR']}",
                        }
                        _m_stats_line = (
                            f"الترتيب: #{_mr['Rank']} | Cases/Day: {_mr['Cases/Day']} | "
                            f"الإنجاز: {_mr['% Achievement from Target']} | الجودة: {_mr['Service Quality']} | AFR: {_mr['AFR']}"
                        )

                _d_from_str = str(d_from)
                _d_to_str = str(d_to)
                _m_disp = _sel_m["display_name"]
                _m_key_id = _sel_m["username"]

                _strength_name = None
                _sp_all = globals().get("_score_parts")
                if _sp_all is not None and not _sp_all.empty:
                    _sp_row = _sp_all[_sp_all["Expert"] == normalize_expert_name(_sel_m["agent_name"])]
                    if not _sp_row.empty:
                        _rr = _sp_row.iloc[0]
                        _cand = {
                            "الجودة": (float(_rr["Quality /35"]), 35.0, "🔍 دعم وتحفيز — تحسين الجودة والدقة"),
                            "الإنتاجية": (float(_rr["Count /30"]), 30.0, "📈 دعم وتحفيز — رفع الإنتاجية"),
                            "سرعة الرد": (float(_rr["Response /20"]), 20.0, "⏱️ دعم وتحفيز — تحسين سرعة الرد"),
                            "المتابعة والتصعيد": (float(_rr["Escalation /15"]), 15.0, "📧 دعم وتحفيز — المتابعة والتصعيد بالإيميل"),
                        }
                        _wk, (_wv, _wm, _wt) = min(_cand.items(), key=lambda kv: kv[1][0] / kv[1][1])
                        _best_k, (_bv, _bm, _bt) = max(_cand.items(), key=lambda kv: kv[1][0] / kv[1][1])
                        if _bv / _bm >= 0.7:
                            _strength_name = {"الجودة": "الجودة والدقة", "الإنتاجية": "الإنتاجية وحجم الشغل",
                                              "سرعة الرد": "سرعة الرد", "المتابعة والتصعيد": "المتابعة والتوثيق مع الشركات"}[_best_k]
                        if _wv / _wm < 0.8:
                            st.markdown(
                                "<div dir='rtl' style='text-align:right; padding:8px 12px; border-radius:10px; "
                                "background:rgba(245,158,11,0.12); border:1px solid rgba(245,158,11,0.35); font-size:0.9rem; margin-bottom:8px;'>"
                                f"💡 أضعف بند عند <b>{html.escape(_m_disp)}</b>: <b>{_wk}</b> (<span dir='ltr'>{_wv:.1f}/{_wm:.0f}</span>) — القالب المقترح: {html.escape(_wt)}</div>",
                                unsafe_allow_html=True)
                _c_p1, _c_p2 = st.columns(2)
                with _c_p1:
                    _preset_kind = st.selectbox(
                        "قالب الرسالة",
                        [
                            "⚡ سرعة الاستجابة والالتزام بالـ SLA",
                            "🎯 دقة وجودة العمل وتقليل الإرجاع",
                            "🚀 إنتاجية عالية وثبات في الأداء",
                            "🤝 أثر مباشر ودعم للتيم والشيفت",
                            "🌱 دفعة تقدير وتحفيز معنوي",
                            "🏗️ دعم وتحفيز — خطة بناء الأسبوع",
                            "🌅 دعم وتحفيز — بداية جديدة وفرصة تانية",
                            "⏱️ دعم وتحفيز — تحسين سرعة الرد",
                            "🔍 دعم وتحفيز — تحسين الجودة والدقة",
                            "📈 دعم وتحفيز — رفع الإنتاجية",
                            "📧 دعم وتحفيز — المتابعة والتصعيد بالإيميل",
                            "☕ دعم وتحفيز — دعوة لكلمة وجهاً لوجه",
                            "🔥 دعم وتحفيز — تحدي الأسبوع",
                            "🙌 دعم وتحفيز — تقدير التحسن",
                            "✍️ رسالة مخصصة"
                        ],
                        key="mot_preset_kind"
                    )
                _is_support = "دعم وتحفيز" in _preset_kind
                with _c_p2:
                    if _is_support:
                        _closing_prompt = st.selectbox(
                            "ختام داعم مقترح",
                            [
                                "ثقتي فيك كبيرة، ومتحمس أشوف خطوتك الجاية.",
                                "أنا مؤمن بيك ومعاك خطوة بخطوة، وأي وقت تحتاجني أنا موجود.",
                                "كل خطوة صغيرة بنبنيها سوا بتفرق، ومكمّلين.",
                                "بابي مفتوح في أي وقت، ومتتردّدش تكلمني."
                            ],
                            key="mot_closing_support"
                        )
                    else:
                        _closing_prompt = st.selectbox(
                            "ختام تشجيعي مقترح",
                            [
                                "استمرارك بالمستوى ده بيفرق جداً في تجربة الفروع والفريق.",
                                "مجهودك متشاف ومقدّر، ومكملين بنفس الروح العالية.",
                                "إضافة حقيقية للتيم — ربنا يبارك في مجهودك ودايماً للأفضل."
                            ],
                            key="mot_closing_kind"
                        )

                _highlight_parts = []
                if _m_stats_dict:
                    if _m_stats_dict.get("AFR") and _m_stats_dict["AFR"] != "00:00:00":
                        _highlight_parts.append(f"بمتوسط استجابة {_m_stats_dict['AFR']}")
                    if _m_stats_dict.get("الجودة"):
                        _highlight_parts.append(f"وجودة {_m_stats_dict['الجودة']}")
                    if _m_stats_dict.get("Cases/Day"):
                        _highlight_parts.append(f"بمعدل {_m_stats_dict['Cases/Day']} حالة/يوم")
                _highlight_txt = (" (" + "، ".join(_highlight_parts) + ")") if _highlight_parts else ""

                _default_subj = f"🌟 تقدير خاص لمجهودك ({_m_disp}) — {_d_from_str} إلى {_d_to_str}"
                if _is_support:
                    _default_subj, _support_body = _build_support_message(
                        _preset_kind, _m_disp, _d_from_str, _d_to_str,
                        afr=_m_stats_dict.get("AFR"), cpd=_m_stats_dict.get("Cases/Day"), closing=_closing_prompt, strength=_strength_name)
                    _default_msg = _support_body
                elif "سرعة الاستجابة" in _preset_kind:
                    _default_msg = (
                        f"يعطيك ألف عافية يا {_m_disp}! 👏\n\n"
                        f"حبيت أشكرك بشكل خاص على سرعتك العالية في الرد والالتزام بالـ SLA{_highlight_txt} "
                        f"خلال الفترة ({_d_from_str} إلى {_d_to_str}). {_closing_prompt}"
                    )
                elif "جودة العمل" in _preset_kind:
                    _default_msg = (
                        f"عاش يا {_m_disp}! 🎯\n\n"
                        f"شكراً على دقتك العالية والتزامك بأعلى معايير الجودة{_highlight_txt} في مراجعة وتقفيل الطلبات "
                        f"خلال الفترة ({_d_from_str} إلى {_d_to_str}). {_closing_prompt}"
                    )
                elif "إنتاجية عالية" in _preset_kind:
                    _default_msg = (
                        f"ألف شكر يا {_m_disp} على مجهودك وحماسك المستمر! 🚀\n\n"
                        f"أداؤك وإنتاجيتك{_highlight_txt} خلال الفترة ({_d_from_str} إلى {_d_to_str}) نموذج ممتاز للتيم كله. "
                        f"{_closing_prompt}"
                    )
                elif "أثر مباشر" in _preset_kind:
                    _default_msg = (
                        f"تسلم إيدك يا {_m_disp}! 🤝\n\n"
                        f"وجودك وتأثيرك في الشغل{_highlight_txt} خلال الفترة ({_d_from_str} إلى {_d_to_str}) ساعدوا التيم يخفف الضغط "
                        f"ويحافظ على انسيابية المتابعة. {_closing_prompt}"
                    )
                elif "دفعة تقدير" in _preset_kind:
                    _default_msg = (
                        f"تحية كبيرة ليك يا {_m_disp}! 🌱\n\n"
                        f"حبيت أقولك إن مجهودك والتزامك{_highlight_txt} خلال الفترة ({_d_from_str} إلى {_d_to_str}) محل تقدير كبير عندي. "
                        f"{_closing_prompt}"
                    )
                else:
                    _default_msg = (
                        f"أهلاً يا {_m_disp}،\n\n"
                        f"حبيت أشكرك على مجهودك المتميز{_highlight_txt} في الفترة ({_d_from_str} إلى {_d_to_str}). {_closing_prompt}"
                    )

                _state_sig = f"{_m_key_id}|{_preset_kind}|{_closing_prompt}|{_d_from_str}|{_d_to_str}|{_m_stats_line}"
                if st.session_state.get("_last_kudos_sig") != _state_sig:
                    st.session_state["_last_kudos_sig"] = _state_sig
                    st.session_state["mot_kudos_subj"] = _default_subj
                    st.session_state["mot_kudos_body"] = _default_msg
                    st.session_state["mot_inc_stats"] = bool(_m_stats_dict) and not _is_support

                _kudos_subj = st.text_input("عنوان الإيميل", key="mot_kudos_subj")
                _kudos_body = st.text_area("نص الرسالة", height=150, key="mot_kudos_body")
                _include_my_stats = st.checkbox("إرفاق ملخص أرقامي في الفترة المحددة داخل الإيميل", value=bool(_m_stats_dict), key="mot_inc_stats")

                def _bidi_safe(_t):
                    # returns ESCAPED html: numbers / dates / times wrapped in LTR spans so RTL text does not scramble them
                    _out, _last = [], 0
                    for _m in re.finditer(r'#?\d(?:[\d:.,/\-]*\d)?%?', _t):
                        _out.append(html.escape(_t[_last:_m.start()]))
                        _out.append('<span dir="ltr" style="unicode-bidi:embed;">' + html.escape(_m.group(0)) + '</span>')
                        _last = _m.end()
                    _out.append(html.escape(_t[_last:]))
                    return "".join(_out).replace("\n", "<br>")

                _stats_box_html = ""
                if _include_my_stats and _m_stats_dict:
                    _items = list(_m_stats_dict.items())
                    _rows_html = ""
                    for _ri in range(0, len(_items), 2):
                        _pair = _items[_ri:_ri + 2]
                        _tds = ""
                        for _k, _v in _pair:
                            _tds += (
                                '<td width="50%" valign="top" style="padding:4px;">'
                                '<div style="background-color:#ffffff; border:1px solid #dbeafe; border-radius:10px; padding:10px 6px; text-align:center;">'
                                f'<div style="font-size:12px; color:#64748b; font-weight:700; margin-bottom:3px;">{html.escape(_k)}</div>'
                                f'<div dir="ltr" style="font-size:16px; color:#0f172a; font-weight:800;">{html.escape(_v)}</div>'
                                '</div></td>'
                            )
                        if len(_pair) == 1: _tds += '<td width="50%" style="padding:4px;">&nbsp;</td>'
                        _rows_html += f'<tr>{_tds}</tr>'
                    _stats_box_html = (
                        '<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0" '
                        'style="width:100%; margin:16px 0; background-color:#eff6ff; border:1px solid #bfdbfe; border-right:4px solid #2563eb; border-radius:12px;">'
                        '<tr><td style="padding:12px 12px 6px;">'
                        '<div style="font-size:13px; font-weight:800; color:#1e3a8a; margin-bottom:6px;">'
                        f'📊 ملخص أدائك (<span dir="ltr">{html.escape(_d_from_str)}</span> ← <span dir="ltr">{html.escape(_d_to_str)}</span>)</div>'
                        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;">{_rows_html}</table>'
                        '</td></tr></table>'
                    )

                _hdr_title = "💛 رسالة دعم وتحفيز" if _is_support else "🌟 رسالة شكر وتقدير"
                _hdr_solid = "#0f766e" if _is_support else "#1d4ed8"
                _hdr_grad = ("linear-gradient(135deg,#0f766e 0%,#14b8a6 100%)" if _is_support
                             else "linear-gradient(135deg,#1d4ed8 0%,#2563eb 60%,#0ea5e9 100%)")
                _sign_off = "معاك دايماً،" if _is_support else "مع خالص التقدير،"
                _kudos_html = (
                    '<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
                    '<style>@import url("https://fonts.googleapis.com/css2?family=Cairo:wght@500;600;700;800&display=swap");</style></head>'
                    '<body style="margin:0; padding:8px; background-color:transparent; font-family:Cairo, Tahoma, Arial, sans-serif;">'
                    '<table role="presentation" dir="rtl" width="100%" cellpadding="0" cellspacing="0" '
                    'style="width:100%; max-width:660px; margin:0 auto; border:1px solid #e2e8f0; border-radius:16px; background-color:#ffffff; border-collapse:separate;">'
                    f'<tr><td bgcolor="{_hdr_solid}" style="background-color:{_hdr_solid}; background-image:{_hdr_grad}; padding:14px 20px; color:#ffffff; border-radius:16px 16px 0 0;">'
                    '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr>'
                    f'<td align="right" style="font-size:16px; font-weight:800; color:#ffffff;">{_hdr_title}</td>'
                    f'<td align="left" dir="ltr" style="font-size:12px; color:#ffffff; white-space:nowrap;">{html.escape(_d_from_str)} → {html.escape(_d_to_str)}</td>'
                    '</tr></table></td></tr>'
                    '<tr><td style="padding:20px 22px; text-align:right; line-height:1.8; color:#1e293b; font-size:15px;">'
                    f'<div style="margin:0 0 10px 0;">{_bidi_safe(_kudos_body)}</div>'
                    f'{_stats_box_html}'
                    '<div style="margin-top:16px; padding-top:12px; border-top:1px dashed #cbd5e1; color:#475569; font-size:13.5px;">'
                    f'{_sign_off}<br><b style="color:#0f172a; font-size:14px;">{html.escape(_admin_sender_name)}</b>'
                    '</div></td></tr></table></body></html>'
                )

                _kudos_preview_h = 580 if _stats_box_html else 330
                st.markdown("##### 👀 معاينة الإيميل")
                st.components.v1.html(_kudos_html, height=_kudos_preview_h, scrolling=False)

                _kc1, _kc2 = st.columns(2)
                with _kc1:
                    if st.button("🚀 إرسال الإيميل الآن", use_container_width=True, type="primary", key="btn_send_kudos"):
                        with st.spinner("جاري إرسال الإيميل..."):
                            _ok_k = send_custom_html_email(
                                _sel_m["email"],
                                _kudos_subj,
                                _kudos_html,
                                f"{_kudos_body}\n\n{_m_stats_line if _include_my_stats else ''}",
                                _admin_sender_name
                            )
                            if _ok_k:
                                st.success(f"✅ تم إرسال الإيميل إلى {_sel_m['display_name']} ({_sel_m['email']}) بنجاح!")
                            else:
                                st.error("❌ تعذر الإرسال. تأكد من إعدادات SMTP في Secrets.")
                with _kc2:
                    _gm_kudos_url = f"https://mail.google.com/mail/?view=cm&fs=1&to={urllib.parse.quote(_sel_m['email'])}&su={urllib.parse.quote(_kudos_subj)}&body={urllib.parse.quote(_kudos_body)}"
                    st.markdown(f'<a href="{_gm_kudos_url}" target="_blank" style="display:block; padding:0.55rem 1rem; background-color:#f1f5f9; color:#0f172a; text-decoration:none; border-radius:10px; font-weight:700; font-size:0.92rem; text-align:center; border:1px solid #cbd5e1;">🌐 فتح كمسودة في Gmail</a>', unsafe_allow_html=True)

        with _mot_t2:
            _all_team_emails = [m["email"] for m in _email_members if m["email"]]
            st.markdown(f"**المستلمون ({len(_all_team_emails)} عضو):** `{', '.join(_all_team_emails) if _all_team_emails else 'لا يوجد إيميلات مسجلة'}`")

            _top3_names = []
            if "sc" in locals() and not sc.empty:
                _top3_names = sc.head(3)["Expert"].tolist()
            _top3_txt = "، ".join(_top3_names) if _top3_names else "الأوائل في الترتيب"

            _tot_d = total if "total" in locals() else 0
            _avg_d = curr_avg_per_day if "curr_avg_per_day" in locals() else 0.0
            _afr_d = fmt_m(curr_afr_val) if "curr_afr_val" in locals() else "00:00:00"
            _tat_d = fmt_m(curr_tat_val) if "curr_tat_val" in locals() else "00:00:00"

            _team_theme = st.selectbox(
                "فكرة / زاوية إيميل الفريق",
                [
                    "🎯 تركيز اليوم الواحد (One Focus Theme)",
                    "👏 تقدير روح الفريق وأبطال الفترات المزدحمة",
                    "📈 تطور الفريق ومؤشرات الأداء للفترة",
                    "💬 سؤال سريع لتسهيل الشغل اليوم"
                ],
                key="mot_team_theme"
            )

            _default_d_subj = f"📣 نبض التيم وتركيز اليوم ({caption_text})"
            if "تركيز اليوم الواحد" in _team_theme:
                _default_d_note = (
                    f"صباح الخير / مساء الخير يا أبطال! 🌟\n\n"
                    f"تحية كبيرة لكل واحد في التيم على مجهوده خلال الفترة ({caption_text}).\n"
                    f"تركيزنا النهاردة بسيط وواضح: الحفاظ على سرعة الرد (AFR حالياً {_afr_d}) وتقفيل الحالات بدقة من أول مرة، "
                    f"مع تقدير خاص للمراكز المتقدمة حالياً: {_top3_txt}."
                )
            elif "تقدير روح الفريق" in _team_theme:
                _default_d_note = (
                    f"يعطيكم ألف عافية يا أبطال! 👏\n\n"
                    f"أكتر حاجة بتميزنا في الفترة ({caption_text}) هي روح التعاون وقت الضغط وتغطية بعضنا في الشيفتات.\n"
                    f"أبرز المراكز المتقدمة حالياً: {_top3_txt}. خلونا نكمل بنفس الروح الإيجابية والتكاتف."
                )
            elif "تطور الفريق" in _team_theme:
                _default_d_note = (
                    f"مساء الخير / صباح الخير يا تيم! 📈\n\n"
                    f"ملخص شغلنا خلال الفترة ({caption_text}): إجمالي {_tot_d:,} تيكت بمتوسط {_avg_d:.1f} يومياً، "
                    f"ومؤشرات AFR ({_afr_d}) وTAT ({_tat_d}).\n"
                    f"أبرز المتقدمين في الترتيب حالياً: {_top3_txt}. خطوة ورا خطوة بنعلي المستوى أكتر."
                )
            else:
                _default_d_note = (
                    f"أهلاً يا أبطال! 💬\n\n"
                    f"شكراً لمجهودكم المستمر خلال الفترة ({caption_text}) وأداء المراكز المتقدمة حالياً: {_top3_txt}.\n"
                    f"لو في أي نقطة عطلتكم أو أي فكرة تسهل الشغل النهاردة، شاركوني بيها عشان نظبطها سوا."
                )

            _daily_sig = f"{_team_theme}|{caption_text}|{_top3_txt}|{_tot_d}|{_avg_d:.1f}|{_afr_d}|{_tat_d}"
            if st.session_state.get("_last_daily_sig") != _daily_sig:
                st.session_state["_last_daily_sig"] = _daily_sig
                st.session_state["mot_daily_subj"] = _default_d_subj
                st.session_state["mot_daily_note"] = _default_d_note

            _daily_subj = st.text_input("عنوان الإيميل اليومي التحفيزي", key="mot_daily_subj")
            _daily_note = st.text_area("رسالة التحفيز / تركيز اليوم", height=145, key="mot_daily_note")

            _tot_d = total if "total" in locals() else 0
            _avg_d = curr_avg_per_day if "curr_avg_per_day" in locals() else 0.0
            _afr_d = fmt_m(curr_afr_val) if "curr_afr_val" in locals() else "00:00:00"
            _tat_d = fmt_m(curr_tat_val) if "curr_tat_val" in locals() else "00:00:00"

            _daily_html = (
                '<!DOCTYPE html><html><head><meta charset="utf-8">'
                '<style>@import url("https://fonts.googleapis.com/css2?family=Cairo:wght@500;600;700;800&display=swap");'
                'body{margin:0;padding:8px;background:transparent;font-family:"Cairo",Tahoma,Arial,sans-serif;}</style></head><body>'
                '<div dir="rtl" style="text-align:right; line-height:1.8; color:#1e293b; max-width:660px; margin:0 auto; '
                'border:1px solid #e2e8f0; border-radius:16px; background:#ffffff; overflow:hidden; '
                'box-shadow:0 4px 14px rgba(15,23,42,0.06);">'
                '<div style="background:linear-gradient(135deg,#1e3a8a 0%,#1d4ed8 60%,#2563eb 100%); '
                'padding:14px 20px; color:#ffffff; display:flex; align-items:center; justify-content:space-between;">'
                '<span style="font-size:16px; font-weight:800;">📣 ملخص وتحفيز التيم اليومي</span>'
                f'<span style="font-size:12px; background:rgba(255,255,255,0.18); padding:3px 10px; border-radius:999px;" dir="ltr">{html.escape(str(caption_text))}</span>'
                '</div>'
                '<div style="padding:20px 22px;">'
                f'<p style="white-space:pre-line; margin:0 0 14px 0; font-size:14.5px; color:#1e293b;">{html.escape(_daily_note)}</p>'
                '<table dir="ltr" style="width:100%; border-collapse:separate; border-spacing:8px 0; margin:14px 0; font-size:13px; text-align:center;">'
                '<tr>'
                '<th style="background:#f8fafc; color:#475569; padding:8px; border-radius:8px 8px 0 0; border:1px solid #e2e8f0;">Tickets Count</th>'
                '<th style="background:#f8fafc; color:#475569; padding:8px; border-radius:8px 8px 0 0; border:1px solid #e2e8f0;">Avg / Day</th>'
                '<th style="background:#f8fafc; color:#475569; padding:8px; border-radius:8px 8px 0 0; border:1px solid #e2e8f0;">Avg AFR</th>'
                '<th style="background:#f8fafc; color:#475569; padding:8px; border-radius:8px 8px 0 0; border:1px solid #e2e8f0;">Avg TAT</th>'
                '</tr>'
                '<tr>'
                f'<td style="background:#ffffff; padding:10px; font-weight:800; font-size:14px; color:#0f172a; border:1px solid #e2e8f0; border-top:none; border-radius:0 0 8px 8px;">{_tot_d:,}</td>'
                f'<td style="background:#ffffff; padding:10px; font-weight:800; font-size:14px; color:#2563eb; border:1px solid #e2e8f0; border-top:none; border-radius:0 0 8px 8px;">{_avg_d:.1f}</td>'
                f'<td style="background:#ffffff; padding:10px; font-weight:800; font-size:14px; color:#059669; border:1px solid #e2e8f0; border-top:none; border-radius:0 0 8px 8px;">{_afr_d}</td>'
                f'<td style="background:#ffffff; padding:10px; font-weight:800; font-size:14px; color:#d97706; border:1px solid #e2e8f0; border-top:none; border-radius:0 0 8px 8px;">{_tat_d}</td>'
                '</tr>'
                '</table>'
                '<div style="margin-top:16px; padding-top:12px; border-top:1px dashed #cbd5e1; color:#475569; font-size:13.5px;">'
                'بالتوفيق للجميع،<br>'
                f'<b style="color:#0f172a; font-size:14px;">{html.escape(_admin_sender_name)}</b>'
                '</div>'
                '</div>'
                '</div></body></html>'
            )

            st.markdown("##### 👀 معاينة الإيميل اليومي")
            st.components.v1.html(_daily_html, height=400, scrolling=False)

            _dc1, _dc2 = st.columns(2)
            with _dc1:
                if st.button("🚀 إرسال الإيميل اليومي لكل التيم", use_container_width=True, type="primary", disabled=not _all_team_emails, key="btn_send_daily_all"):
                    _sent_ok = 0
                    _sent_fail = 0
                    with st.spinner("جاري إرسال الإيميل التحفيزي للتيم..."):
                        for _m in _email_members:
                            if _m["email"]:
                                if send_custom_html_email(_m["email"], _daily_subj, _daily_html, _daily_note, _admin_sender_name):
                                    _sent_ok += 1
                                else:
                                    _sent_fail += 1
                    if _sent_ok > 0 and _sent_fail == 0:
                        st.success(f"✅ تم إرسال الإيميل اليومي بنجاح إلى {_sent_ok} من أعضاء التيم!")
                    elif _sent_ok > 0:
                        st.warning(f"⚠️ تم الإرسال لـ {_sent_ok} أعضاء وتعذر الإرسال لـ {_sent_fail}. راجع إعدادات SMTP.")
                    else:
                        st.error("❌ فشل الإرسال. تأكد من إعدادات SMTP في Secrets.")
            with _dc2:
                _bcc_str = ",".join(_all_team_emails)
                _gm_daily_url = f"https://mail.google.com/mail/?view=cm&fs=1&bcc={urllib.parse.quote(_bcc_str)}&su={urllib.parse.quote(_daily_subj)}&body={urllib.parse.quote(_daily_note)}"
                st.markdown(f'<a href="{_gm_daily_url}" target="_blank" style="display:block; padding:0.55rem 1rem; background-color:#f1f5f9; color:#0f172a; text-decoration:none; border-radius:10px; font-weight:700; font-size:0.92rem; text-align:center; border:1px solid #cbd5e1;">🌐 فتح مسودة جماعية في Gmail</a>', unsafe_allow_html=True)


st.info(f"⏱️ Operational Sync Status: Metrics loaded completely across {len(df)} synced records.")
# --- END OF SCRIPT ---
