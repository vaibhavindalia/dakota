"""Institutional PDF Exporter for Dakota Unified Research Reports.

Generates multi-page, publication-quality, branded PDF dossiers using ReportLab:
- Running headers and dynamic 'Page X of Y' numbering via NumberedCanvas
- Detailed model comparison: QN Quantitative Surveillance vs. JAV Linguistic Causal LLM vs. 5-Pillar Risk Engine
- Official SEBI / Exchange regulatory enforcement table
- Comprehensive source provenance and verified citation bindings
- Unicode and Indian currency (Rs.) sanitization
"""
from __future__ import annotations

import html
import io
import re
from typing import Any, List

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.pdfgen import canvas
from reportlab.platypus import (
    HRFlowable,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from src.intelligence.research_orchestrator import (
    ComponentStatus,
    UnifiedResearchResult,
)


def _clean_text_for_pdf(text: Any) -> str:
    """Sanitize strings for standard ReportLab Helvetica fonts."""
    if text is None:
        return "N/A"
    s = str(text)
    # Replace Indian currency symbol with Rs.
    s = s.replace("₹", "Rs. ")
    # Replace common Unicode quotes and dashes with ASCII
    s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    s = s.replace("—", " - ").replace("–", " - ").replace("•", "*")
    # Strip emojis or unencodable chars above \u00ff
    s = re.sub(r"[^\x00-\xff]", "", s)
    return html.escape(s)


class ResearchNumberedCanvas(canvas.Canvas):
    """Two-pass canvas to dynamically compute and draw 'Page X of Y' and running headers."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._saved_page_states: List[Any] = []

    def showPage(self) -> None:
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_page_decorations(num_pages)
            super().showPage()
        super().save()

    def draw_page_decorations(self, page_count: int) -> None:
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#64748b"))

        # Running Header (pages > 1)
        if self._pageNumber > 1:
            self.drawString(54, 800, "DAKOTA FINANCIAL INTELLIGENCE • INSTITUTIONAL RESEARCH REPORT")
            self.drawRightString(540, 800, "CONFIDENTIAL / FORENSIC SURVEILLANCE REVIEW")
            self.setStrokeColor(colors.HexColor("#cbd5e1"))
            self.setLineWidth(0.5)
            self.line(54, 794, 540, 794)

        # Running Footer (all pages)
        self.setStrokeColor(colors.HexColor("#e2e8f0"))
        self.setLineWidth(0.5)
        self.line(54, 45, 540, 45)

        footer_text = "Dakota Surveillance Terminal | Unified Research & Model Dossier | Not an official SEBI finding"
        self.drawString(54, 32, footer_text)
        page_str = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(540, 32, page_str)
        self.restoreState()


def render_research_pdf(result: UnifiedResearchResult) -> bytes:
    """Render a comprehensive unified research report into a downloadable PDF buffer."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54,
    )

    styles = getSampleStyleSheet()

    # Base typographic styles
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#0f172a"),
        spaceAfter=6,
    )
    subtitle_style = ParagraphStyle(
        "ReportSubtitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#475569"),
        spaceAfter=14,
    )
    h1_style = ParagraphStyle(
        "SectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=16,
        textColor=colors.HexColor("#0369a1"),
        spaceBefore=14,
        spaceAfter=6,
        keepWithNext=True,
    )
    h2_style = ParagraphStyle(
        "SubSectionHeading",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#0f172a"),
        spaceBefore=8,
        spaceAfter=4,
        keepWithNext=True,
    )
    body_style = ParagraphStyle(
        "ReportBody",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        leading=12.5,
        textColor=colors.HexColor("#1e293b"),
        spaceAfter=6,
    )
    callout_style = ParagraphStyle(
        "CalloutText",
        parent=styles["Normal"],
        fontName="Helvetica-Oblique",
        fontSize=8,
        leading=11.5,
        textColor=colors.HexColor("#334155"),
    )
    table_cell = ParagraphStyle(
        "TableCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10.5,
        textColor=colors.HexColor("#1e293b"),
    )
    table_cell_bold = ParagraphStyle(
        "TableCellBold",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10.5,
        textColor=colors.HexColor("#0f172a"),
    )
    badge_style = ParagraphStyle(
        "BadgeText",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=colors.white,
        alignment=1,
    )

    story: List[Any] = []

    # 1. Header Banner & Title
    story.append(Paragraph(f"DAKOTA FORENSIC SURVEILLANCE • RESEARCH DOSSIER", ParagraphStyle(
        "TopTag",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#0284c7"),
        spaceAfter=4,
    )))

    story.append(Paragraph(
        f"<b>{_clean_text_for_pdf(result.ticker)}</b>: {_clean_text_for_pdf(result.company_name)}",
        title_style,
    ))

    obs_window = _clean_text_for_pdf(result.as_of_date or "Live Session / Current Observation")
    story.append(Paragraph(
        f"<b>Research ID:</b> <code>{_clean_text_for_pdf(result.research_id)}</code> &nbsp;|&nbsp; "
        f"<b>Observation Window:</b> {obs_window} &nbsp;|&nbsp; "
        f"<b>Generated:</b> {_clean_text_for_pdf(result.created_at_utc[:16].replace('T', ' '))} UTC &nbsp;|&nbsp; "
        f"<b>Status:</b> <b>{_clean_text_for_pdf(result.overall_status.value)}</b>",
        subtitle_style,
    ))

    story.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#0284c7"), spaceAfter=10))

    # 2. Executive Summary Callout Box
    story.append(Paragraph("1. Executive Summary & Synthesis", h1_style))
    exec_summary_box = [
        [Paragraph(f"<b>Core Finding:</b> {_clean_text_for_pdf(result.executive_summary)}", body_style)],
        [Paragraph(f"<b>Investigation Scope:</b> {_clean_text_for_pdf(result.query)}", callout_style)],
    ]
    t_summary = Table(exec_summary_box, colWidths=[486])
    t_summary.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#cbd5e1")),
        ("PADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 4),
    ]))
    story.append(t_summary)
    story.append(Spacer(1, 10))

    # 3. Multi-Model Architecture Overview Grid
    story.append(Paragraph("2. Analytical Architecture & Component Breakdown", h1_style))
    overview_headers = [
        Paragraph("<b>Analytical Component</b>", table_cell_bold),
        Paragraph("<b>Model / Version</b>", table_cell_bold),
        Paragraph("<b>Execution Device</b>", table_cell_bold),
        Paragraph("<b>Status</b>", table_cell_bold),
        Paragraph("<b>Latency</b>", table_cell_bold),
    ]
    overview_rows = [overview_headers]

    for comp_key, comp in result.components.items():
        st_color = "#16a34a" if comp.status == ComponentStatus.COMPLETED else "#dc2626" if comp.status == ComponentStatus.FAILED else "#0284c7"
        overview_rows.append([
            Paragraph(f"<b>{_clean_text_for_pdf(comp.component_name)}</b>", table_cell),
            Paragraph(_clean_text_for_pdf(comp.model_version_or_id or "Standard"), table_cell),
            Paragraph(_clean_text_for_pdf(comp.execution_device or "CPU"), table_cell),
            Paragraph(f"<font color='{st_color}'><b>{_clean_text_for_pdf(comp.status.value)}</b></font>", table_cell),
            Paragraph(f"{comp.latency_ms:.1f} ms", table_cell),
        ])

    t_overview = Table(overview_rows, colWidths=[150, 110, 116, 65, 45])
    t_overview.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("PADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(t_overview)
    story.append(Spacer(1, 12))

    # 4. Detailed Component Findings
    # Section 3A: Model 1: QN Quantitative Surveillance Model
    if "qn_surveillance" in result.components:
        qn_comp = result.components["qn_surveillance"]
        story.append(Paragraph("3. Model 1: QN Quantitative Manipulation Surveillance", h1_style))
        if qn_comp.status == ComponentStatus.COMPLETED:
            d = qn_comp.data
            prob = d.get("manipulation_probability", 0.0)
            thresh = d.get("effective_threshold", 0.0)
            alert = d.get("alert_triggered", False)
            risk_band = d.get("risk_band", "Low")
            factors = d.get("top_factor_reasons", [])

            alert_badge = "<font color='#dc2626'><b>YES (ACTIONABLE ALERT)</b></font>" if alert else "<font color='#16a34a'><b>NO (BELOW THRESHOLD)</b></font>"

            qn_metrics = [
                [
                    Paragraph(f"<b>Model Version:</b> {_clean_text_for_pdf(qn_comp.model_version_or_id)}", table_cell),
                    Paragraph(f"<b>Anomalous Pattern Probability:</b> <b>{prob*100:.2f}%</b>", table_cell),
                ],
                [
                    Paragraph(f"<b>Operating Decision Threshold:</b> {thresh*100:.2f}%", table_cell),
                    Paragraph(f"<b>Surveillance Alert Status:</b> {alert_badge}", table_cell),
                ],
                [
                    Paragraph(f"<b>Assigned Risk Band:</b> <b>{_clean_text_for_pdf(risk_band)}</b>", table_cell),
                    Paragraph(f"<b>Execution Device:</b> {_clean_text_for_pdf(qn_comp.execution_device)}", table_cell),
                ],
            ]
            t_qn = Table(qn_metrics, colWidths=[243, 243])
            t_qn.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(t_qn)

            if factors:
                story.append(Spacer(1, 4))
                factors_str = "<br/>• ".join(_clean_text_for_pdf(f) for f in factors[:4])
                story.append(Paragraph(f"<b>Key Contributing Microstructure Factors:</b><br/>• {factors_str}", body_style))

            story.append(Paragraph(
                "<i>Methodological Note: QN is a calibrated machine learning surveillance model trained to detect anomalous market microstructure patterns. A high probability indicates surveillance priority and warrants forensic inspection, but does not constitute statutory proof of fraud.</i>",
                callout_style,
            ))
        else:
            story.append(Paragraph(f"<b>QN Surveillance Status:</b> {_clean_text_for_pdf(qn_comp.error_message or 'Unavailable')}", body_style))
        story.append(Spacer(1, 10))

    # Section 3B: Model 2: JAV Linguistic Causal Intelligence Subsystem
    if "jav_intelligence" in result.components:
        jav_comp = result.components["jav_intelligence"]
        story.append(Paragraph("4. Model 2: JAV Linguistic Causal Intelligence Subsystem", h1_style))
        if jav_comp.status == ComponentStatus.COMPLETED:
            jd = jav_comp.data
            w_label = jd.get("winning_label", "Unknown")
            conf = jd.get("confidence", 0.0)
            probs = jd.get("probabilities", {})
            analyzed_text = jd.get("analyzed_text", "")
            raw_logits = jd.get("raw_logits", {})

            jav_metrics = [
                [
                    Paragraph(f"<b>Language Model:</b> {_clean_text_for_pdf(jav_comp.model_version_or_id)}", table_cell),
                    Paragraph(f"<b>Execution Device:</b> {_clean_text_for_pdf(jav_comp.execution_device)}", table_cell),
                ],
                [
                    Paragraph(f"<b>Winning Classification:</b> <b>{_clean_text_for_pdf(w_label)}</b>", table_cell_bold),
                    Paragraph(f"<b>Confidence Score:</b> <b>{conf*100:.2f}%</b>", table_cell),
                ],
                [
                    Paragraph(f"<b>Forward Pass Executed:</b> True", table_cell),
                    Paragraph(f"<b>Autoregressive Tokens:</b> 0 (Answer-Boundary Causal Logits)", table_cell),
                ],
            ]
            t_jav = Table(jav_metrics, colWidths=[243, 243])
            t_jav.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(t_jav)

            story.append(Spacer(1, 4))
            story.append(Paragraph(f"<b>Analyzed Supporting Text / Statement:</b><br/><i>\"{_clean_text_for_pdf(analyzed_text)}\"</i>", body_style))

            if probs:
                prob_parts = [f"<b>{_clean_text_for_pdf(k)}:</b> {v*100:.1f}%" for k, v in probs.items()]
                story.append(Paragraph(f"<b>Softmax Probability Distribution:</b> {', '.join(prob_parts)}", body_style))

            story.append(Paragraph(
                "<i>Methodological Note: JAV evaluates the linguistic semantic stance of supporting textual evidence using exact causal logit evaluation. It interprets text, not trading order books.</i>",
                callout_style,
            ))
        else:
            story.append(Paragraph(f"<b>JAV Intelligence Status:</b> {_clean_text_for_pdf(jav_comp.error_message or 'Unavailable')}", body_style))
        story.append(Spacer(1, 10))

    # Section 3C: Dakota 5-Pillar Deterministic Risk Engine
    if "risk_engine" in result.components:
        re_comp = result.components["risk_engine"]
        story.append(Paragraph("5. Dakota 5-Pillar Deterministic Risk Engine", h1_style))
        if re_comp.status == ComponentStatus.COMPLETED:
            rd = re_comp.data
            r_score = rd.get("score", 0)
            r_band = rd.get("band", "Unknown")
            r_contribs = rd.get("contributions", {})
            r_reasons = rd.get("reasons", [])

            re_rows = [
                [
                    Paragraph("<b>Pillar</b>", table_cell_bold),
                    Paragraph("<b>Pillar Description</b>", table_cell_bold),
                    Paragraph("<b>Points</b>", table_cell_bold),
                ],
                [
                    Paragraph("Promoter Integrity", table_cell),
                    Paragraph("Pledged shares, frequent promoter turnover, directorship flags", table_cell),
                    Paragraph(f"{r_contribs.get('promoter', 0)} pts", table_cell),
                ],
                [
                    Paragraph("Market Footprint", table_cell),
                    Paragraph("Abnormal volume bursts, sudden price jumps, delivery skew", table_cell),
                    Paragraph(f"{r_contribs.get('market_footprint', 0)} pts", table_cell),
                ],
                [
                    Paragraph("Coordination Signals", table_cell),
                    Paragraph("Telegram promotion, synchronized tips, circular broker patterns", table_cell),
                    Paragraph(f"{r_contribs.get('coordination', 0)} pts", table_cell),
                ],
                [
                    Paragraph("Financial Integrity", table_cell),
                    Paragraph("Cash flow vs net profit divergence, contingent liabilities", table_cell),
                    Paragraph(f"{r_contribs.get('financial_integrity', 0)} pts", table_cell),
                ],
                [
                    Paragraph("Structure & Governance", table_cell),
                    Paragraph("Complex cross-holdings, auditor resignations, related party loans", table_cell),
                    Paragraph(f"{r_contribs.get('structure', 0)} pts", table_cell),
                ],
                [
                    Paragraph(f"<b>Total Score: {r_score}/100</b>", table_cell_bold),
                    Paragraph(f"<b>Risk Band: {_clean_text_for_pdf(r_band)}</b>", table_cell_bold),
                    Paragraph(f"<b>{r_score} pts</b>", table_cell_bold),
                ],
            ]
            t_re = Table(re_rows, colWidths=[120, 290, 76])
            t_re.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("PADDING", (0, 0), (-1, -1), 4),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f8fafc")),
            ]))
            story.append(t_re)

            if r_reasons:
                story.append(Spacer(1, 4))
                reasons_str = "<br/>• ".join(_clean_text_for_pdf(r) for r in r_reasons[:4])
                story.append(Paragraph(f"<b>Primary Triggered Signals:</b><br/>• {reasons_str}", body_style))
        story.append(Spacer(1, 10))

    # Section 3D: Official Regulatory Enforcement Orders
    if "regulatory_evidence" in result.components:
        reg_comp = result.components["regulatory_evidence"]
        story.append(Paragraph("6. Official Regulatory Enforcement & Disciplinary Orders", h1_style))
        if reg_comp.status == ComponentStatus.COMPLETED:
            records = reg_comp.data.get("records", [])
            if records:
                reg_headers = [
                    Paragraph("<b>Authority</b>", table_cell_bold),
                    Paragraph("<b>Order Ref</b>", table_cell_bold),
                    Paragraph("<b>Period</b>", table_cell_bold),
                    Paragraph("<b>Summary & Caveats</b>", table_cell_bold),
                ]
                reg_table_rows = [reg_headers]
                for rec in records:
                    reg_table_rows.append([
                        Paragraph(f"<b>{_clean_text_for_pdf(rec.get('regulator_or_authority'))}</b>", table_cell),
                        Paragraph(f"<code>{_clean_text_for_pdf(rec.get('order_reference') or rec.get('event_id'))}</code>", table_cell),
                        Paragraph(f"{_clean_text_for_pdf(rec.get('start_date'))} to {_clean_text_for_pdf(rec.get('end_date'))}", table_cell),
                        Paragraph(f"{_clean_text_for_pdf(rec.get('summary'))}<br/><font color='#64748b'>Caveats: {_clean_text_for_pdf(rec.get('caveats'))}</font>", table_cell),
                    ])
                t_reg = Table(reg_table_rows, colWidths=[70, 95, 105, 216])
                t_reg.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                    ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                    ("PADDING", (0, 0), (-1, -1), 4),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ]))
                story.append(t_reg)
            else:
                story.append(Paragraph("<i>No formal regulatory enforcement orders (SEBI, BSE, NSE, SAT) recorded for this security in the verified repository.</i>", body_style))
        story.append(Spacer(1, 10))

    # 5. Key Verified Findings & Citations
    if result.key_findings:
        story.append(Paragraph("7. Key Verified Findings", h1_style))
        findings_headers = [
            Paragraph("<b>Severity</b>", table_cell_bold),
            Paragraph("<b>Observation Type</b>", table_cell_bold),
            Paragraph("<b>Finding / Claim Statement</b>", table_cell_bold),
            Paragraph("<b>Evidence Citations</b>", table_cell_bold),
        ]
        finding_rows = [findings_headers]
        for f in result.key_findings:
            sev_color = "#dc2626" if f.severity in ("critical", "high") else "#d97706" if f.severity == "medium" else "#16a34a"
            cits = ", ".join(f"[{c}]" for c in f.supporting_evidence_ids) if f.supporting_evidence_ids else "—"
            finding_rows.append([
                Paragraph(f"<font color='{sev_color}'><b>{_clean_text_for_pdf(f.severity.upper())}</b></font>", table_cell),
                Paragraph(_clean_text_for_pdf(f.status.replace('_', ' ').title()), table_cell),
                Paragraph(_clean_text_for_pdf(f.claim), table_cell),
                Paragraph(f"<b>{_clean_text_for_pdf(cits)}</b>", table_cell),
            ])
        t_findings = Table(finding_rows, colWidths=[55, 90, 275, 66])
        t_findings.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("PADDING", (0, 0), (-1, -1), 4),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.append(t_findings)
        story.append(Spacer(1, 10))

    # 6. Source Provenance Table
    if result.source_list:
        story.append(Paragraph("8. Source Provenance & Data References", h1_style))
        source_headers = [
            Paragraph("<b>ID</b>", table_cell_bold),
            Paragraph("<b>Source Name / Provider</b>", table_cell_bold),
            Paragraph("<b>Source Type</b>", table_cell_bold),
            Paragraph("<b>Observation Type</b>", table_cell_bold),
            Paragraph("<b>Confidence</b>", table_cell_bold),
        ]
        source_rows = [source_headers]
        for s in result.source_list:
            source_rows.append([
                Paragraph(f"<b>[{_clean_text_for_pdf(s.get('id'))}]</b>", table_cell_bold),
                Paragraph(_clean_text_for_pdf(s.get("name")), table_cell),
                Paragraph(_clean_text_for_pdf(str(s.get("type")).upper()), table_cell),
                Paragraph(_clean_text_for_pdf(str(s.get("observation_type", "directly_observed")).replace('_', ' ').title()), table_cell),
                Paragraph(f"{int(s.get('confidence', 0)*100)}%", table_cell),
            ])
        t_sources = Table(source_rows, colWidths=[40, 186, 80, 120, 60])
        t_sources.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("PADDING", (0, 0), (-1, -1), 4),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ]))
        story.append(t_sources)
        story.append(Spacer(1, 10))

    # 7. Analytical Distinctions & Disclaimers
    story.append(Paragraph("9. Compliance Boundaries & Grounded Distinctions", h1_style))
    for k, v in result.distinctions.items():
        label_title = k.replace("_", " ").title()
        story.append(Paragraph(f"• <b>{_clean_text_for_pdf(label_title)}:</b> {_clean_text_for_pdf(v)}", body_style))

    if result.limitations:
        story.append(Spacer(1, 4))
        story.append(Paragraph("<b>Documented Research Limitations:</b>", h2_style))
        for lim in result.limitations:
            story.append(Paragraph(f"• {_clean_text_for_pdf(lim)}", callout_style))

    # Disclaimer Box
    story.append(Spacer(1, 10))
    disclaimer_text = (
        "<b>REGULATORY AND STATUTORY DISCLAIMER:</b> This research report was automatically generated by the Dakota Financial "
        "Surveillance System. All analytical metrics (including QN Anomaly Probability, JAV Linguistic Causal Stance, and the 5-Pillar Risk Score) "
        "are quantitative indicators designed solely for surveillance prioritization and forensic triage. They do NOT constitute legal proof of "
        "fraud, statutory market manipulation, or insider trading without formal adjudication by the Securities and Exchange Board of India (SEBI) "
        "or an authorized appellate tribunal. Dakota does not provide financial, legal, or investment advice."
    )
    t_disclaimer = Table([[Paragraph(disclaimer_text, callout_style)]], colWidths=[486])
    t_disclaimer.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fef2f2")),
        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#ef4444")),
        ("PADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(t_disclaimer)

    doc.build(story, canvasmaker=ResearchNumberedCanvas)
    return buf.getvalue()
