"""Read-only JNPA training gap analytics and report downloads.

Uses existing training/compliance_targets tables; manpower is maintained separately.
No attendance records are modified by this module.
"""
from __future__ import annotations

import io
import re
from collections import defaultdict

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

TERMINALS = {"APM Terminals", "DP World", "NSFT", "NSDT", "PSA Mumbai"}
TANK_FARMS = {
    "Ganesh Benzoplast (GBL)", "IMC", "IOCL", "Sea Lord / AVTL",
    "Frigorifico Allana", "Suraj Agro", "Shell India", "Aegis Vopak",
}

ORG_ALIASES = {
    "DPW": "DP World", "DP WORLD": "DP World", "NSICT": "DP World",
    "NSIGT": "DP World", "D P WORLD": "DP World",
    "NHAVA SHEVA INTERNATIONAL CONTAINER TERMINAL": "DP World",
    "BMCT": "PSA Mumbai", "PSA": "PSA Mumbai", "PSA MUMBAI": "PSA Mumbai",
    "PSA MUMBAI TERMINAL": "PSA Mumbai",
    "GTI": "APM Terminals", "APM": "APM Terminals",
    "APM TERMINALS": "APM Terminals", "MAERSK": "APM Terminals",
    "MEARSK": "APM Terminals",
    "NSFT": "NSFT", "NHAVA SHEVA FREEPORT TERMINAL": "NSFT",
    "NHAVA SHEVA FREEPORT TERMINALS": "NSFT",
    "NSDT": "NSDT", "NHAVA SHEVA DISTRIPARKS TERMINAL": "NSDT",
    "NHAVA SHEVA DISTRIPARKS TERMINALS": "NSDT",
    "GBL": "Ganesh Benzoplast (GBL)", "GANESH BENZOPLAST": "Ganesh Benzoplast (GBL)",
    "GANESH BENZOPLAST LTD": "Ganesh Benzoplast (GBL)",
    "GANESH BENZOPLAST LIMITED": "Ganesh Benzoplast (GBL)",
    "SHELL": "Shell India", "SHELL INDIA": "Shell India",
    "SHELL INDIA MARKETS": "Shell India",
    "SHELL INDIA MARKETS PVT LTD": "Shell India",
    "BHARAT SHELL": "Shell India",
    "IMC": "IMC", "IMC LTD": "IMC", "IMC LIMITED": "IMC",
    "IOCL": "IOCL", "INDIAN OIL CORPORATION LTD": "IOCL",
    "SURAJ AGRO": "Suraj Agro", "SURAJ AGRO INDUSTRIES": "Suraj Agro",
    "SURGI AGRO": "Suraj Agro",  # REVIEW: probable spelling variant
    "FRIGORIFICO ALLANA": "Frigorifico Allana",
    "FRIGORIFICO ALLANA PVT LTD": "Frigorifico Allana",
    "SEA LORD CONTAINERS AVTL": "Sea Lord / AVTL",
    "SEA LORD CONTAINERS": "Sea Lord / AVTL",
    "AEGIS VOPAK": "Aegis Vopak", "AEGIS VOPAK TERMINALS LTD": "Aegis Vopak",
    "AEGIS VOPAK TERMINALS LIMITED": "Aegis Vopak",
}

# Only explicit course title equivalents are collapsed; unrelated courses remain distinct.
COURSE_ALIASES = {
    "IMDG BASIC": "IMDG Basic",
    "IMDG CODE BASIC": "IMDG Basic",
    "IMDG 1 DAY": "IMDG Basic",
    "IMDG ADVANCE": "IMDG Advanced",
    "IMDG ADVANCED": "IMDG Advanced",
    "IMDG CODE ADVANCED": "IMDG Advanced",
    "IMDG 3 DAYS": "IMDG Advanced",
    "ISPS CODE": "ISPS Code",
    "ISPS CODE PORT SECURITY AWARENESS": "ISPS Code",
    "CYBER SECURITY": "Cyber Security",
    "CHEMICAL SAFETY": "Chemical Safety",
    "ELECTRICAL SAFETY": "Electrical Safety",
    "FIRE SAFETY": "Fire Safety",
    "DEFENSIVE DRIVING": "Defensive Driving",
    "RADIOLOGICAL EMERGENCY MANAGEMENT": "Radiological Emergency Management",
    "HEALTH AND SAFETY": "Health & Safety",
    "HEALTH SAFETY": "Health & Safety",
    "HEALTH & SAFETY": "Health & Safety",
    "SAFE PIGGING OPERATION": "Safe Pigging Operations",
    "SAFE PIGGING OPERATIONS": "Safe Pigging Operations",
    "QRT DISASTER MANAGEMENT": "Disaster Management",
    "DISASTER MANAGEMENT": "Disaster Management",
    "DISASTER MANAGEMENT PLAN": "Disaster Management Plan",
}


def norm(value):
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", str(value or "").upper()).split())


def organisation_name(value):
    key = norm(value)
    if not key:
        return "Not specified"
    if key in ORG_ALIASES:
        return ORG_ALIASES[key]
    if "POLICE" in key:
        return "Maharashtra Police"
    return str(value).strip()


def training_topic(value):
    key = norm(value)
    return COURSE_ALIASES.get(key, str(value or "").strip() or "Not specified")


def org_category(value):
    if value in TERMINALS:
        return "Terminals"
    if value in TANK_FARMS:
        return "Tank Farms"
    return "Others"


def normal_phone(value):
    val = str(value or "").strip()
    if val.endswith(".0"):
        val = val[:-2]
    digits = re.sub(r"\D", "", val)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


def read_optional_table(client, name):
    try:
        rows, offset = [], 0
        while True:
            chunk = client.table(name).select("*").range(offset, offset + 999).execute().data or []
            rows.extend(chunk)
            if len(chunk) < 1000:
                break
            offset += 1000
        return pd.DataFrame(rows), None
    except Exception as exc:
        return pd.DataFrame(), str(exc)


def clean_attendance(raw):
    data = raw.copy()
    if data.empty:
        return pd.DataFrame(columns=["organisation", "category", "topic", "person_key"])
    if "organisation" not in data:
        data["organisation"] = ""
    if "organisation_raw" not in data:
        data["organisation_raw"] = ""
    if "course" not in data:
        data["course"] = ""
    if "phone" not in data:
        data["phone"] = ""
    data["organisation"] = [
        organisation_name(v if pd.notna(v) and str(v).strip() else w)
        for v, w in zip(data.organisation, data.organisation_raw)
    ]
    data["topic"] = data.course.map(training_topic)
    data["category"] = data.organisation.map(org_category)
    data["person_key"] = data.phone.map(normal_phone)
    return data


def build_compliance(attendance, targets):
    """Only targets explicitly entered by staff can define a pending count."""
    names = ["organisation", "category", "topic", "required", "recorded",
             "unique_contacts", "credited", "pending"]
    if targets.empty:
        return pd.DataFrame(columns=names), 0
    base = targets.copy()
    for column in ("organisation", "course", "required_participants"):
        if column not in base:
            return pd.DataFrame(columns=names), 0
    base["organisation"] = base.organisation.map(organisation_name)
    base["topic"] = base.course.map(training_topic)
    base["required"] = pd.to_numeric(base.required_participants, errors="coerce")
    base = base[base.required.notna() & (base.required > 0)]
    if base.empty:
        return pd.DataFrame(columns=names), 0
    # When two aliases resolve to the same organisation/topic, take the largest
    # approved target instead of incorrectly adding duplicate headcounts.
    duplicates = int(base.duplicated(["organisation", "topic"]).sum())
    base = base.groupby(["organisation", "topic"], as_index=False).required.max()
    base["required"] = base.required.astype(int)
    recorded = attendance.groupby(["organisation", "topic"]).size().rename("recorded")
    valid = attendance[attendance.person_key.ne("")]
    distinct = valid.groupby(["organisation", "topic"]).person_key.nunique().rename("unique_contacts")
    base = base.join(recorded, on=["organisation", "topic"])
    base = base.join(distinct, on=["organisation", "topic"])
    base[["recorded", "unique_contacts"]] = base[["recorded", "unique_contacts"]].fillna(0).astype(int)
    base["credited"] = base[["required", "unique_contacts"]].min(axis=1)
    base["pending"] = (base.required - base.credited).clip(lower=0)
    base["category"] = base.organisation.map(org_category)
    return base[names], duplicates


def get_manpower(raw):
    if raw.empty or not {"organisation", "manpower"}.issubset(raw.columns):
        return pd.DataFrame(columns=["organisation", "manpower"])
    result = raw.copy()
    result["organisation"] = result.organisation.map(organisation_name)
    result["manpower"] = pd.to_numeric(result.manpower, errors="coerce")
    result = result[result.manpower.notna() & (result.manpower >= 0)]
    # Multiple alias entries must never inflate manpower.
    return result.groupby("organisation", as_index=False).manpower.max()


def pie_chart(credited, pending, label):
    fig = go.Figure(go.Pie(
        labels=["Credited (provisional)", "Pending"],
        values=[int(credited), int(pending)],
        hole=0.57,
        marker={"colors": ["#17844e", "#df554c"]},
        textinfo="value",
        hovertemplate="%{label}: %{value:,}<extra></extra>",
        sort=False,
    ))
    fig.update_layout(
        title={"text": label, "font": {"size": 15}},
        height=265,
        margin=dict(l=5, r=5, t=42, b=5),
        showlegend=False,
        annotations=[dict(text=f"{int(pending):,}<br>pending", x=.5, y=.5,
                          showarrow=False, font=dict(size=13))],
    )
    return fig


def build_excel(detail, org_summary, topic_summary, attend_summary):
    output = io.BytesIO()
    notes = pd.DataFrame([
        {"Important note": "Required targets must be entered and approved by an administrator."},
        {"Important note": "Credited = distinct valid mobile numbers per organisation and topic, capped at target."},
        {"Important note": "Credits are provisional: designation, attendance certification and identity need verification."},
        {"Important note": "A missing target or manpower is N/A, not zero."},
        {"Important note": "A multi-day course gives one credit per valid contact for the mapped topic."},
        {"Important note": "Organisation aliases and explicitly equivalent course names are consolidated."},
        {"Important note": "Manpower and training requirements are different units: a person may need many courses."},
    ])
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        org_summary.to_excel(writer, sheet_name="Organisations", index=False)
        topic_summary.to_excel(writer, sheet_name="Training topics", index=False)
        detail.to_excel(writer, sheet_name="Topic x Organisation", index=False)
        attend_summary.to_excel(writer, sheet_name="Participation records", index=False)
        notes.to_excel(writer, sheet_name="Method", index=False)
        for sheet in writer.book:
            ws = writer.book[sheet]
            ws.freeze_panes = "A2"
            ws.auto_filter.ref = ws.dimensions
            for col in ws.columns:
                first = col[0].column_letter
                ws.column_dimensions[first].width = min(
                    52, max(14, max(len(str(cell.value or "")) for cell in col[:150]) + 3)
                )
    return output.getvalue()


def build_ppt(org_summary, topic_summary, detail):
    from pptx import Presentation
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)

    def title_slide(title, subtitle):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        shape = slide.shapes.add_textbox(Inches(.7), Inches(.6), Inches(12), Inches(.9))
        para = shape.text_frame.paragraphs[0]
        para.text = title
        para.font.size = Pt(28)
        para.font.bold = True
        para.font.color.rgb = RGBColor(20, 54, 87)
        sub = slide.shapes.add_textbox(Inches(.7), Inches(1.6), Inches(12), Inches(.6))
        p = sub.text_frame.paragraphs[0]
        p.text = subtitle
        p.font.size = Pt(14)
        p.font.color.rgb = RGBColor(90, 100, 110)
        return slide

    def table_slide(heading, frame, cols, page_subtitle):
        slide = title_slide(heading, page_subtitle)
        shown = frame.head(13)
        table = slide.shapes.add_table(len(shown) + 1, len(cols),
                                       Inches(.55), Inches(2.3),
                                       Inches(12.25), Inches(min(4.7, .37*(len(shown)+1)))).table
        for i, column in enumerate(cols):
            table.cell(0, i).text = column
        for j, (_, row) in enumerate(shown.iterrows(), start=1):
            for i, column in enumerate(cols):
                value = row.get(column)
                table.cell(j, i).text = "N/A" if pd.isna(value) else (
                    f"{int(value):,}" if isinstance(value, (int, float)) else str(value))
        for cell in table.rows[0].cells:
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor(28, 67, 102)
            for p in cell.text_frame.paragraphs:
                for run in p.runs:
                    run.font.color.rgb = RGBColor(255, 255, 255)
                    run.font.bold = True
                    run.font.size = Pt(11)
        for row in table.rows[1:]:
            for cell in row.cells:
                for p in cell.text_frame.paragraphs:
                    for run in p.runs:
                        run.font.size = Pt(10)

    title_slide("JNPA | Pending Training Review",
                "Training requirement and attendance analysis · provisional credits · counts only")
    if not org_summary.empty:
        table_slide("Organisation-wise Training Gaps",
                    org_summary.sort_values("Pending", ascending=False),
                    ["Organisation", "Manpower", "Eligible training", "Credited", "Pending"],
                    "Approved targets only; missing manpower shown as N/A")
    if not topic_summary.empty:
        table_slide("Highest Pending Training Topics",
                    topic_summary.sort_values("Pending", ascending=False),
                    ["Training topic", "Eligible training", "Credited", "Pending"],
                    "One completion credit per person / topic / organisation")
    for organisation in sorted(detail.organisation.unique()):
        subset = detail[detail.organisation.eq(organisation)].sort_values("pending", ascending=False)
        view = subset.rename(columns={"topic": "Training topic", "required": "Eligible",
                                      "credited": "Credited", "pending": "Pending"})
        table_slide(organisation + " | Pending Topics", view,
                    ["Training topic", "Eligible", "Credited", "Pending"],
                    "Numeric counts · credits provisional pending cadre/completion verification")
    title_slide("Review Decisions", "Confirm targets and manpower; verify cadre eligibility; issue nominations; update records")
    out = io.BytesIO()
    prs.save(out)
    return out.getvalue()


def build_pdf(org_summary, topic_summary):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=landscape(A4),
                            leftMargin=30, rightMargin=30, topMargin=28, bottomMargin=28)
    styles = getSampleStyleSheet()
    flow = [Paragraph("JNPA HSSE | Pending Training Review", styles["Title"]),
            Paragraph("All numbers represent organisation-course requirements. Completion credits are provisional.", styles["Normal"]),
            Spacer(1, 16)]
    for name, df in [("Organisation-wise gaps", org_summary),
                     ("Training topic-wise gaps", topic_summary)]:
        flow.append(Paragraph(name, styles["Heading2"]))
        if df.empty:
            flow.append(Paragraph("No approved targets available.", styles["Normal"]))
            continue
        cols = list(df.columns)
        items = [cols]
        for _, rec in df.iterrows():
            items.append(["N/A" if pd.isna(rec[col]) else f"{int(rec[col]):,}"
                          if isinstance(rec[col], (int, float)) else str(rec[col])[:45]
                          for col in cols])
        tbl = Table(items, repeatRows=1, hAlign="LEFT")
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1c4366")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("GRID", (0, 0), (-1, -1), .3, colors.lightgrey),
        ]))
        flow.extend([tbl, Spacer(1, 14)])
    doc.build(flow)
    return out.getvalue()


def render(client, raw_attendance, role, user_id):
    st.header("Training Compliance & Gap Analysis")
    st.caption("Live Supabase records · organisation-wise and topic-wise pie charts · number counts only")
    attendance = clean_attendance(raw_attendance)
    targets_raw, targets_error = read_optional_table(client, "compliance_targets")
    manpower_raw, manpower_error = read_optional_table(client, "organisation_manpower")
    detail, duplicates = build_compliance(attendance, targets_raw)
    manpower = get_manpower(manpower_raw)

    if targets_error:
        st.warning("Compliance target table is not accessible. Run the setup SQL and configure approved training targets.")
    if manpower_error:
        st.info("Manpower master is not installed or is inaccessible. Install the SQL table to show manpower figures.")
    if duplicates:
        st.warning(f"{duplicates} overlapping organisation/topic target aliases were merged using the largest approved target. Please review them.")

    st.info("Participation is not the same as completion. 'Credited' uses unique valid mobile numbers for a topic, capped by the approved target; individual eligibility and successful completion remain unverified. Missing targets show N/A.")

    categories = ["All", "Terminals", "Tank Farms", "Others"]
    category = st.selectbox("Organisation category", categories, key="gap_category")
    org_list = sorted(set(attendance.organisation) | set(detail.organisation) |
                      set(manpower.organisation))
    org_options = [o for o in org_list if category == "All" or org_category(o) == category]
    selected_orgs = st.multiselect("Organisations (blank = all in category)", org_options,
                                   key="gap_orgs")
    topics = sorted(set(attendance.topic) | set(detail.topic))
    selected_topics = st.multiselect("Training topics (blank = all)", topics, key="gap_topics")

    filtered_att = attendance[attendance.organisation.isin(org_options)].copy()
    filtered = detail[detail.organisation.isin(org_options)].copy()
    if selected_orgs:
        filtered_att = filtered_att[filtered_att.organisation.isin(selected_orgs)]
        filtered = filtered[filtered.organisation.isin(selected_orgs)]
    if selected_topics:
        filtered_att = filtered_att[filtered_att.topic.isin(selected_topics)]
        filtered = filtered[filtered.topic.isin(selected_topics)]

    active_orgs = selected_orgs or org_options
    known_manpower = manpower[manpower.organisation.isin(active_orgs)]
    if selected_topics:
        st.caption("Manpower remains the whole organisation headcount; training slots reflect selected topics.")

    total_required = int(filtered.required.sum()) if len(filtered) else 0
    total_credited = int(filtered.credited.sum()) if len(filtered) else 0
    total_pending = int(filtered.pending.sum()) if len(filtered) else 0
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Known manpower", f"{int(known_manpower.manpower.sum()):,}" if len(known_manpower) else "N/A")
    m2.metric("Eligible training", f"{total_required:,}" if len(filtered) else "N/A")
    m3.metric("Credited (provisional)", f"{total_credited:,}" if len(filtered) else "N/A")
    m4.metric("Pending", f"{total_pending:,}" if len(filtered) else "N/A")
    m5.metric("Participation records", f"{len(filtered_att):,}")

    group_cols = ["required", "credited", "pending"]
    if len(filtered):
        os = filtered.groupby("organisation", as_index=False)[group_cols].sum()
        ts = filtered.groupby("topic", as_index=False)[group_cols].sum()
    else:
        os = pd.DataFrame(columns=["organisation"] + group_cols)
        ts = pd.DataFrame(columns=["topic"] + group_cols)
    org_att = filtered_att.groupby("organisation").size().rename("Participation records")
    org_summary = (os.rename(columns={"organisation": "Organisation", "required": "Eligible training",
                                      "credited": "Credited", "pending": "Pending"})
                   .join(org_att, on="Organisation"))
    org_summary = org_summary.join(manpower.set_index("organisation").manpower.rename("Manpower"),
                                   on="Organisation")
    org_summary = org_summary[["Organisation", "Manpower", "Eligible training",
                               "Credited", "Pending", "Participation records"]]
    topic_summary = ts.rename(columns={"topic": "Training topic", "required": "Eligible training",
                                        "credited": "Credited", "pending": "Pending"})
    att_summary = (filtered_att.groupby(["category", "organisation", "topic"], as_index=False)
                   .size().rename(columns={"category": "Category", "organisation": "Organisation",
                                           "topic": "Training topic", "size": "Participation records"}))

    organisation_tab, topic_tab, matrix_tab, report_tab = st.tabs([
        "Organisation-wise", "Training topic-wise", "Pending training matrix", "Download reports"
    ])
    with organisation_tab:
        st.subheader("Pending training by organisation")
        st.dataframe(org_summary.sort_values("Pending", ascending=False),
                     hide_index=True, use_container_width=True)
        if len(os):
            st.plotly_chart(go.Figure(go.Bar(
                x=os.sort_values("pending", ascending=False).organisation,
                y=os.sort_values("pending", ascending=False).pending,
                name="Pending", marker_color="#df554c",
                hovertemplate="%{x}: %{y:,}<extra></extra>")).update_layout(
                    height=370, yaxis_title="Pending training requirements", xaxis_title=""),
                use_container_width=True)
        st.subheader("Pie chart for every organisation")
        ordered = os.sort_values("pending", ascending=False).to_dict("records")
        for i in range(0, len(ordered), 3):
            cols = st.columns(3)
            for col, item in zip(cols, ordered[i:i+3]):
                with col:
                    st.plotly_chart(pie_chart(item["credited"], item["pending"],
                                             item["organisation"]), use_container_width=True,
                                    key=f"org_pie_{i}_{norm(item['organisation'])}")
        if not len(ordered):
            st.info("Enter approved organisation-and-topic targets to calculate pending training charts.")

    with topic_tab:
        st.subheader("Pending training by topic")
        st.dataframe(topic_summary.sort_values("Pending", ascending=False),
                     hide_index=True, use_container_width=True)
        st.subheader("Pie chart for every training topic")
        ordered = ts.sort_values("pending", ascending=False).to_dict("records")
        for i in range(0, len(ordered), 3):
            cols = st.columns(3)
            for col, item in zip(cols, ordered[i:i+3]):
                with col:
                    st.plotly_chart(pie_chart(item["credited"], item["pending"],
                                             item["topic"]), use_container_width=True,
                                    key=f"topic_pie_{i}_{norm(item['topic'])}")
        if not len(ordered):
            st.info("No approved training targets are configured for this selection.")

    with matrix_tab:
        st.subheader("Training topic × Organisation")
        if len(filtered):
            matrix = filtered.pivot_table(
                index="topic", columns="organisation", values="pending",
                aggfunc="sum")  # Missing target must stay blank / N/A.
            st.dataframe(matrix, use_container_width=True)
            st.caption("Blank cells mean no approved target is configured; they do not mean zero pending.")
            st.subheader("Detailed eligibility and participation")
            st.dataframe(filtered.sort_values(["category", "organisation", "topic"]),
                         hide_index=True, use_container_width=True)
        else:
            st.info("No approved target matrix available yet.")

    with report_tab:
        st.subheader("Generate review meeting reports")
        st.caption("Exports are generated from the current filters and live database records.")
        st.download_button(
            "Download Excel report", build_excel(filtered, org_summary, topic_summary, att_summary),
            file_name="JNPA_Training_Gap_Analysis.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        st.download_button(
            "Download PowerPoint report", build_ppt(org_summary, topic_summary, filtered),
            file_name="JNPA_Pending_Training_Review.pptx",
            mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )
        st.download_button(
            "Download PDF report", build_pdf(org_summary, topic_summary),
            file_name="JNPA_Training_Gap_Review.pdf", mime="application/pdf",
        )

    if role == "admin":
        st.divider()
        st.subheader("Admin: Organisation manpower master")
        st.caption("Only enter verified workforce numbers. Unknown organisation manpower must stay N/A.")
        available = sorted(set(org_list) | TERMINALS | TANK_FARMS)
        if not manpower_error and available:
            with st.form("manpower_gap_editor"):
                organisation = st.selectbox("Organisation", available)
                existing = manpower[manpower.organisation.eq(organisation)]
                default = int(existing.iloc[0].manpower) if len(existing) else 0
                headcount = st.number_input("Verified total manpower", min_value=0, step=1,
                                            value=default)
                if st.form_submit_button("Save manpower"):
                    try:
                        client.table("organisation_manpower").upsert(
                            {"organisation": organisation, "manpower": int(headcount),
                             "updated_by": user_id},
                            on_conflict="organisation",
                        ).execute()
                        st.success("Verified manpower saved.")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Could not save manpower: {exc}")
        st.caption("Set eligible training requirements in the existing 'Training compliance' Admin editor.")



























# Live Supabase training gap integration

TERMINALS.update({"BPCL", "JSW"})


def load_live_gap(client):
    rows = []
    offset = 0

    while True:
        response = (
            client.table("training_gap_summary")
            .select("*")
            .order("organisation")
            .order("training_topic")
            .range(offset, offset + 999)
            .execute()
        )

        chunk = response.data or []
        rows.extend(chunk)

        if len(chunk) < 1000:
            break

        offset += len(chunk)

    return pd.DataFrame(rows)


def render(client, raw_attendance, role, user_id):

    st.header("JNPA HSSE - Training Gap Analysis")

    st.caption(
        "Live Supabase data | Organisation-wise and "
        "Training topic-wise analysis"
    )

    try:
        df = load_live_gap(client)
        def fetch_rows(table, fields, order):
            rows = []
            while True:
                chunk = client.table(table).select(fields).order(order).range(len(rows), len(rows)+999).execute().data or []
                rows.extend(chunk)
                if len(chunk) < 1000:
                    return pd.DataFrame(rows, columns=fields.split(","))
        aliases = fetch_rows("organisation_aliases", "alias,organisation,category", "alias")
        courses = fetch_rows("training_aliases", "alias,course", "alias")
        raw = fetch_rows("training", "id,organisation,organisation_raw,course", "id")
        def key(v):
            return " ".join(str(v).upper().split()) if pd.notna(v) else ""
        om = dict(zip(aliases.alias.map(key), aliases.organisation))
        cm = dict(zip(courses.alias.map(key), courses.course))
        known = {key(x):x for x in df.organisation}
        for x in df.training_topic.unique():
            cm.setdefault(key(x), x)
        def resolve(a,b):
            return known.get(key(om.get(key(a)) or om.get(key(b)) or key(a) or key(b)), "Others")
        att = pd.DataFrame({"organisation":[resolve(a,b) for a,b in zip(raw.organisation,raw.organisation_raw)], "topic":[cm.get(key(x),key(x) or "Unspecified") for x in raw.course]})
        att["category"] = att.organisation.map(org_category)
        att["mapped"] = att.topic.isin(df.training_topic.unique())

        if df.empty:
            st.warning("No training gap data available.")
            return

    except Exception as exc:
        st.error(f"Unable to load training gap data: {exc}")
        return

    df = df.rename(columns={
        "training_topic": "topic",
        "eligible_training": "required",
        "provisional_completed": "credited",
        "provisional_pending": "pending",
        "total_participation": "recorded"
    })

    df["category"] = df["organisation"].map(org_category)

    st.warning(
        "Training credits and pending requirements are "
        "provisional. Individual eligibility and course "
        "completion require verification."
    )

    category = st.selectbox(
        "Organisation category",
        ["All", "Terminals", "Tank Farms", "Others"]
    )

    if category != "All":
        df = df[df["category"] == category]
        att = att[att.category == category]

    organisations = st.multiselect(
        "Select organisations",
        sorted(set(df.organisation) | set(att.organisation))
    )

    if organisations:
        df = df[df["organisation"].isin(organisations)]
        att = att[att.organisation.isin(organisations)]

    topics = st.multiselect(
        "Select training topics",
        sorted(set(df.topic) | set(att.topic))
    )

    if topics:
        df = df[df["topic"].isin(topics)]
        att = att[att.topic.isin(topics)]

    if df.empty:
        st.info("No eligibility targets for this selection; participation only.")

    manpower = df.groupby("organisation")[
        "total_manpower"
    ].max().sum()

    required = df["required"].sum()
    credited = df["credited"].sum()
    pending = df["pending"].sum()

    a, b, c, d, e = st.columns(5)
    e.metric("Total participation", f"{len(att):,}")

    a.metric("Total manpower", f"{manpower:,}" if not df.empty else "N/A")
    b.metric("Eligible training", f"{required:,}" if not df.empty else "N/A")
    c.metric("Provisional completed", f"{credited:,}" if not df.empty else "N/A")
    d.metric("Provisional pending", f"{pending:,}" if not df.empty else "N/A")

    st.caption(
        "Unclassified manpower: "
        f"{df.groupby('organisation')['unclassified_manpower'].max().sum():,}"
    )

    org_summary = df.groupby(
        "organisation", as_index=False
    ).agg(
        Manpower=("total_manpower", "max"),
        required=("required", "sum"),
        credited=("credited", "sum"),
        pending=("pending", "sum"),
        recorded=("recorded", "sum")
    )

    topic_summary = df.groupby(
        "topic", as_index=False
    )[["required", "credited", "pending"]].sum()

    participation = att.groupby("organisation").agg(total=("topic","size"), mapped=("mapped","sum")).reset_index()
    participation["unmapped"] = participation.total - participation.mapped
    display_org = org_summary.merge(participation, on="organisation", how="outer")
    for field in ["total","mapped","unmapped"]:
        display_org[field] = display_org[field].fillna(0).astype(int)
    display_org["Category"] = display_org.organisation.map(org_category)
    display_org = display_org.rename(columns={"organisation":"Organisation","Manpower":"Total manpower","required":"Eligible training","credited":"Provisional completed","pending":"Provisional pending","recorded":"Mapped participation (gap view)","total":"Total participation","mapped":"Mapped topic participation","unmapped":"Unmapped participation"})
    display_topic = topic_summary.merge(att.groupby("topic").size().rename("Total participation"), on="topic", how="outer")
    display_topic["Total participation"] = display_topic["Total participation"].fillna(0).astype(int)
    display_topic = display_topic.rename(columns={"topic":"Training topic","required":"Eligible training","credited":"Provisional completed","pending":"Provisional pending"})
    st.caption("Page filters apply to these reports; sidebar participant and date filters do not apply to the live gap view.")
    tab1, tab2, tab3, tab4 = st.tabs([
        "Organisation-wise",
        "Training topic-wise",
        "Pending training matrix",
        "Download reports"
    ])

    with tab1:

        st.dataframe(
            display_org,
            use_container_width=True,
            hide_index=True
        )

        records = org_summary.to_dict("records")

        for i in range(0, len(records), 3):
            cols = st.columns(3)

            for col, item in zip(cols, records[i:i+3]):
                with col:
                    st.plotly_chart(
                        pie_chart(
                            item["credited"],
                            item["pending"],
                            item["organisation"]
                        ),
                        use_container_width=True,
                        key=f"live_org_{item['organisation']}"
                    )

    with tab2:

        st.dataframe(
            display_topic,
            use_container_width=True,
            hide_index=True
        )

        records = topic_summary.to_dict("records")

        for i in range(0, len(records), 3):
            cols = st.columns(3)

            for col, item in zip(cols, records[i:i+3]):
                with col:
                    st.plotly_chart(
                        pie_chart(
                            item["credited"],
                            item["pending"],
                            item["topic"]
                        ),
                        use_container_width=True,
                        key=f"live_topic_{item['topic']}"
                    )

    with tab3:

        matrix = df.pivot_table(
            index="topic",
            columns="organisation",
            values="pending",
            aggfunc="sum"
        )

        st.dataframe(
            matrix,
            use_container_width=True
        )

        st.dataframe(
            df,
            use_container_width=True,
            hide_index=True
        )

    with tab4:

        org_export = org_summary.rename(columns={
            "organisation": "Organisation",
            "required": "Eligible training",
            "credited": "Credited",
            "pending": "Pending",
            "recorded": "Mapped participation"
        })

        topic_export = topic_summary.rename(columns={
            "topic": "Training topic",
            "required": "Eligible training",
            "credited": "Credited",
            "pending": "Pending"
        })

        output = io.BytesIO()

        with pd.ExcelWriter(
            output, engine="openpyxl"
        ) as writer:

            display_org.to_excel(
                writer,
                sheet_name="Organisations",
                index=False
            )

            display_topic.to_excel(
                writer,
                sheet_name="Training Topics",
                index=False
            )

            att.groupby(["organisation","topic"]).size().rename("Participation").reset_index().to_excel(writer, sheet_name="Participation", index=False)

            df.to_excel(
                writer,
                sheet_name="Detailed Analysis",
                index=False
            )

            matrix.to_excel(
                writer,
                sheet_name="Pending Matrix"
            )

        st.download_button(
            "Download Excel Report",
            output.getvalue(),
            "JNPA_Training_Gap.xlsx"
        )

        st.caption("PowerPoint and PDF contain gap targets only; Excel includes all participation.")
        try:
            st.download_button(
                "Download PowerPoint Report",
                build_ppt(org_export, topic_export, df),
                "JNPA_Training_Gap.pptx"
            )
        except Exception as exc:
            st.warning(f"PowerPoint export: {exc}")

        try:
            st.download_button(
                "Download PDF Report",
                build_pdf(org_export, topic_export),
                "JNPA_Training_Gap.pdf"
            )
        except Exception as exc:
            st.warning(f"PDF export: {exc}")
