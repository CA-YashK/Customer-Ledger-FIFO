import streamlit as st
import pandas as pd
import numpy as np
from datetime import date
import io

st.set_page_config(
    page_title="FIFO Settlement Report",
    page_icon="📊",
    layout="centered"
)

st.markdown("""
    <style>
    .block-container { padding-top: 2rem; padding-bottom: 3rem; }
    .stMetric { background: #F5F4F0; border-radius: 10px; padding: 0.75rem 1rem; }
    </style>
""", unsafe_allow_html=True)

# ── Header ──────────────────────────────────────────────────────────────────
st.markdown("## 📊 FIFO Settlement Report")
st.caption("SAP Customer Ledger · Interest @ 18% p.a. · All processing happens on the server — your file is not stored.")

st.divider()

# ── Step 1: Upload ───────────────────────────────────────────────────────────
st.markdown("#### Step 1 — Upload Ledger File")
uploaded_file = st.file_uploader(
    "Select your SAP Customer Ledger CSV",
    type=["csv"],
    help="Supports latin-1 and UTF-8 encoded SAP exports"
)

# ── Step 2: Settings ─────────────────────────────────────────────────────────
st.markdown("#### Step 2 — Settings")
col1, col2, col3 = st.columns(3)

with col1:
    credit_days = st.number_input(
        "Credit period (days)",
        min_value=0, max_value=365, value=30,
        help="Grace period before interest starts"
    )

with col2:
    interest_rate_pct = st.number_input(
        "Interest rate (% p.a.)",
        min_value=0.0, max_value=100.0, value=18.0, step=0.1,
        help="Annual rate applied on overdue balance"
    )

with col3:
    ob_date = st.date_input(
        "Opening Balance date",
        value=date(2025, 3, 31),
        help="Date assigned to all Opening Balance rows"
    )

interest_rate = interest_rate_pct / 100

# ── Step 3: Run ──────────────────────────────────────────────────────────────
st.markdown("#### Step 3 — Run & Download")

run = st.button("▶  Run FIFO Allocation", type="primary", disabled=(uploaded_file is None))

if run and uploaded_file is not None:

    # ── Load CSV ──────────────────────────────────────────────────────────
    progress = st.progress(0, text="Reading file...")

    try:
        raw_bytes = uploaded_file.read()
        try:
            content = raw_bytes.decode('windows-1252')
        except Exception:
            content = raw_bytes.decode('utf-8', errors='replace')

        df = pd.read_csv(
            io.StringIO(content),
            low_memory=False,
            dtype={'Doc. No.': str}
        )
        df.columns = df.columns.str.strip()

    except Exception as e:
        st.error(f"Could not read file: {e}")
        st.stop()

    progress.progress(15, text="Validating columns...")

    required = ['Customer No.', 'Amount Debit(INR)', 'Amount Credit(INR)',
                'Doc. No.', 'Doc. Date', 'Particulars']
    missing = [c for c in required if c not in df.columns]
    if missing:
        st.error(f"Missing required columns: {', '.join(missing)}\n\nPlease check your CSV headers.")
        st.stop()

    # ── Clean & transform ────────────────────────────────────────────────
    progress.progress(25, text="Cleaning data...")

    df['Amount Debit(INR)']  = pd.to_numeric(df['Amount Debit(INR)'],  errors='coerce').fillna(0)
    df['Amount Credit(INR)'] = pd.to_numeric(df['Amount Credit(INR)'], errors='coerce').fillna(0)
    df['Net Transaction Balance'] = df['Amount Debit(INR)'] - df['Amount Credit(INR)']

    df['Particulars'] = df['Particulars'].fillna('').astype(str).str.strip()
    ob_mask = df['Particulars'].str.contains('Opening Balance', case=False, na=False)
    df.loc[ob_mask, 'Doc. No.']  = 'Opening Balance'
    df.loc[ob_mask, 'Doc. Date'] = ob_date.strftime('%d.%m.%Y')

    df['Doc. Date'] = pd.to_datetime(df['Doc. Date'], dayfirst=True, errors='coerce')
    df = df.sort_values(['Customer No.', 'Doc. Date', 'Doc. No.']).reset_index(drop=True)
    df = df[df['Customer No.'].notna() & (df['Customer No.'].astype(str).str.strip() != '')]

    total_rows = len(df)
    progress.progress(40, text=f"Processing {total_rows:,} rows...")

    # ── FIFO function ────────────────────────────────────────────────────
    def fifo_allocation(group):
        cust_id = group.name
        now = pd.Timestamp.now()

        debits  = group[group['Net Transaction Balance'] > 0].to_dict('records')
        credits = group[group['Net Transaction Balance'] < 0].to_dict('records')

        for c in credits:
            c['Net Transaction Balance'] = abs(c['Net Transaction Balance'])

        results = []
        di, ci = 0, 0

        while di < len(debits) and ci < len(credits):
            inv, pay = debits[di], credits[ci]
            adj = min(inv['Net Transaction Balance'], pay['Net Transaction Balance'])

            inv_date = inv['Doc. Date']
            pay_date = pay['Doc. Date']
            delay     = int((pay_date - inv_date).days) if pd.notna(inv_date) and pd.notna(pay_date) else 0
            net_delay = max(0, delay - credit_days)
            interest  = round(adj * interest_rate * (net_delay / 365), 2) if net_delay > 0 else 0.0

            results.append({
                'Customer No.':                      cust_id,
                'Doc. No.':                          inv.get('Doc. No.', ''),
                'Supplier/Customer Invoice Ref.':    inv.get('Supplier/Customer Invoice Ref.', ''),
                'Individual Invoice Amount':         round(inv['Amount Debit(INR)'] - inv['Amount Credit(INR)'], 2),
                'Payment Doc. No.':                  pay.get('Doc. No.', ''),
                'Invoice Date':                      inv_date.strftime('%d.%m.%Y') if pd.notna(inv_date) else '',
                'Payment Date':                      pay_date.strftime('%d.%m.%Y') if pd.notna(pay_date) else '',
                'Adjusted Amount':                   round(adj, 2),
                'Delay':                             delay,
                'Net Delay':                         net_delay,
                'Interest (18%)':                    interest,
            })

            debits[di]['Net Transaction Balance']  -= adj
            credits[ci]['Net Transaction Balance'] -= adj
            if debits[di]['Net Transaction Balance']  < 0.005: di += 1
            if credits[ci]['Net Transaction Balance'] < 0.005: ci += 1

        # Pending (unmatched) invoices
        for i in range(di, len(debits)):
            inv = debits[i]
            rem = inv['Net Transaction Balance']
            if rem < 0.005:
                continue
            inv_date  = inv['Doc. Date']
            delay     = int((now - inv_date).days) if pd.notna(inv_date) else 0
            net_delay = max(0, delay - credit_days)
            interest  = round(rem * interest_rate * (net_delay / 365), 2) if net_delay > 0 else 0.0

            results.append({
                'Customer No.':                      cust_id,
                'Doc. No.':                          inv.get('Doc. No.', ''),
                'Supplier/Customer Invoice Ref.':    inv.get('Supplier/Customer Invoice Ref.', ''),
                'Individual Invoice Amount':         round(inv['Amount Debit(INR)'] - inv['Amount Credit(INR)'], 2),
                'Payment Doc. No.':                  'Balance Pending',
                'Invoice Date':                      inv_date.strftime('%d.%m.%Y') if pd.notna(inv_date) else '',
                'Payment Date':                      now.strftime('%d.%m.%Y'),
                'Adjusted Amount':                   round(rem, 2),
                'Delay':                             delay,
                'Net Delay':                         net_delay,
                'Interest (18%)':                    interest,
            })

        return pd.DataFrame(results)

    # ── Execute ───────────────────────────────────────────────────────────
    progress.progress(55, text="Running FIFO allocation...")

    try:
        result_df = (
            df.groupby('Customer No.', group_keys=False)
              .apply(fifo_allocation)
              .reset_index(drop=True)
        )
    except Exception as e:
        st.error(f"Error during FIFO allocation: {e}")
        st.stop()

    progress.progress(90, text="Building output CSV...")

    csv_buffer = io.StringIO()
    result_df.to_csv(csv_buffer, index=False, encoding='utf-8-sig')
    csv_bytes = csv_buffer.getvalue().encode('utf-8-sig')

    progress.progress(100, text="Done!")

    # ── Summary metrics ───────────────────────────────────────────────────
    st.divider()
    st.markdown("#### ✅ Allocation complete")

    pending_count = (result_df['Payment Doc. No.'] == 'Balance Pending').sum()
    customers_count = result_df['Customer No.'].nunique()

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Rows processed",  f"{total_rows:,}")
    m2.metric("Customers",        f"{customers_count:,}")
    m3.metric("Allocations",      f"{len(result_df):,}")
    m4.metric("Pending items",    f"{pending_count:,}")

    # ── Preview ────────────────────────────────────────────────────────────
    with st.expander("Preview first 50 rows"):
        st.dataframe(result_df.head(50), use_container_width=True)

    # ── Download ───────────────────────────────────────────────────────────
    st.download_button(
        label="⬇  Download FIFO_Final_Settlement_Report.csv",
        data=csv_bytes,
        file_name="FIFO_Final_Settlement_Report.csv",
        mime="text/csv",
        type="primary"
    )
