"""Payslip PDF, drawn from a frozen payroll line (never recalculated)."""

from __future__ import annotations

import io
from decimal import Decimal

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.configuration import services as config
from apps.employees.services import current_assignment
from apps.tenants.models import Company

from .engine import year_to_date
from .models import PayrollLine


def money(v: object) -> str:
    return f"{Decimal(str(v)):,.2f}"


def ytd_summary(line: PayrollLine) -> dict[str, Decimal]:
    earlier = year_to_date([line.employee_id], line.run.period_start).get(line.employee_id, {})
    keys = ("gross", "total_deductions", "net")
    if "paye" in line.values:
        keys = (*keys, "paye")
    return {k: earlier.get(k, Decimal("0")) + Decimal(line.values.get(k, "0")) for k in keys}


def render_pdf(line: PayrollLine) -> bytes:
    run, emp = line.run, line.employee
    company = Company.objects.get(pk=line.company_id)
    a = current_assignment(emp, run.period_end)
    styles = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"Payslip {line.payslip_number}")
    story = [Paragraph(f"<b>{company.name}</b>", styles["Title"]),
             Paragraph(f"Payslip for {run.period_start:%B %Y}", styles["Heading2"])]
    details = [["Employee", emp.full_name, "Payslip no.", line.payslip_number or "-"],
               ["Employee number", emp.employee_number, "Pay date", f"{run.pay_date:%d %b %Y}"],
               ["Department", a.department.name if a and a.department else "-",
                "Designation", a.designation.name if a and a.designation else "-"]]
    t = Table(details, colWidths=[32 * mm, 55 * mm, 28 * mm, 55 * mm])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9),
                           ("TEXTCOLOR", (0, 0), (0, -1), colors.grey),
                           ("TEXTCOLOR", (2, 0), (2, -1), colors.grey)]))
    story += [t, Spacer(1, 6 * mm)]

    def block(title: str, kind: str, total_label: str, total: object) -> None:
        rows = [[title, "Amount (NGN)"]]
        rows += [[i["name"], money(i["amount"])] for i in line.items if i["kind"] == kind]
        if len(rows) == 1:
            return
        rows.append([total_label, money(total)])
        tb = Table(rows, colWidths=[120 * mm, 50 * mm])
        tb.setStyle(TableStyle([
            ("FONTSIZE", (0, 0), (-1, -1), 10), ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EEF2F6")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.grey)]))
        story.extend([tb, Spacer(1, 4 * mm)])

    block("Earnings", "earning", "Gross pay", line.gross)
    block("Deductions", "deduction", "Total deductions", line.total_deductions)
    net = Table([["NET PAY", money(line.net)]], colWidths=[120 * mm, 50 * mm])
    net.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
                             ("FONTSIZE", (0, 0), (-1, -1), 12),
                             ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                             ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E6F4EA"))]))
    story += [net, Spacer(1, 4 * mm)]
    block("Paid by your employer", "employer", "Employer contributions",
          line.employer_cost - line.gross)
    ytd = ytd_summary(line)
    labels = {"gross": "Gross", "total_deductions": "Deductions", "net": "Net", "paye": "PAYE"}
    width = 130 * mm / len(ytd)
    yt = Table([["Year to date", *[labels[k] for k in ytd]],
                ["", *[money(v) for v in ytd.values()]]],
               colWidths=[40 * mm, *[width] * len(ytd)])
    yt.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9),
                            ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                            ("TEXTCOLOR", (0, 0), (-1, 0), colors.grey)]))
    story.append(yt)
    footer = config.resolve("payroll.payslip_footer", company=company.pk)
    if footer:
        story += [Spacer(1, 6 * mm), Paragraph(footer, styles["Normal"])]
    doc.build(story)
    return buf.getvalue()
