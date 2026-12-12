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

# ================================================================================
#  PAGE CONFIG
# ================================================================================
st.set_page_config(
    page_title="In-Store Requests Dashboard",
    page_icon="💊",
    layout="wide",
    initial_sidebar_state="expanded",
)
