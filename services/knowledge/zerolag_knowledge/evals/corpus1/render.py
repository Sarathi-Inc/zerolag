"""Render the world into documents: PDF, XLSX, DOCX, Markdown, HTML and a scanned PNG.

Rendering is deterministic: reportlab runs with invariant=1, DOCX/XLSX get fixed core
properties and their zip entries are rewritten with a fixed timestamp, the scan uses a
seeded random generator.
"""

from __future__ import annotations

import io
import random
import re
import zipfile
from datetime import datetime
from pathlib import Path
from xml.sax.saxutils import escape

from .world import DOCS_SUBDIR, TRUTH_SUBDIR, World, fnum, human_date, price_per_sqft

FIXED_TIME = datetime(2026, 11, 30, 9, 0, 0)
ZIP_TIME = (2026, 11, 30, 9, 0, 0)
SEED = 20261201
ROWS_ON_FIRST_PAGE = 4  # data rows of a brochure's unit table kept on its first page

AMEN_BLURB = {
    "rooftop jogging track": "a rooftop jogging track on the top of Tower A",
    "sea-view infinity lounge": "a sea-view infinity lounge on the podium level",
    "coconut grove walking trail": "a coconut grove walking trail through the estate",
    "backwater boat jetty": "a backwater boat jetty for residents",
    "lakefront amphitheatre": "a lakefront amphitheatre facing the water",
    "orchid conservatory": "an orchid conservatory in the central courtyard",
}


# ---------------------------------------------------------------- PDF


def _pdf_styles():
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

    ss = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("t", parent=ss["Title"], fontSize=24, leading=28, spaceAfter=6),
        "sub": ParagraphStyle("s", parent=ss["Normal"], fontSize=12, leading=15, spaceAfter=14),
        "h2": ParagraphStyle("h2", parent=ss["Heading2"], fontSize=15, spaceBefore=4, spaceAfter=4),
        "body": ParagraphStyle("b", parent=ss["Normal"], fontSize=10.5, leading=14, spaceAfter=6),
    }


def _fill_to_bottom(leave: float):
    """A flowable that fills a frame except for `leave` points (forces a table to split)."""
    from reportlab.platypus import Flowable

    class FillToBottom(Flowable):
        def wrap(self, aw, ah):
            return aw, max(ah - leave, 0)

        def draw(self):
            return None

    return FillToBottom()


def _build_pdf(path: Path, footer: str, story: list) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    def on_page(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawString(54, 30, f"{footer}    Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        invariant=1,
        title=footer,
        author="Corvane Developers",
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54,
    )
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)


def _grid(data, widths, header=True, row_h=22):
    from reportlab.lib import colors
    from reportlab.platypus import Table, TableStyle

    t = Table(data, colWidths=widths, rowHeights=[row_h] * len(data), repeatRows=1 if header else 0)
    style = [
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]
    if header:
        style += [
            ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ]
    else:
        style += [("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold")]
    t.setStyle(TableStyle(style))
    return t


def _overview_rows(w: World, key: str, *, flyer: bool = False) -> list[list[str]]:
    p = w.projects[key]
    fields = {f["key"]: f for f in w.d["contradiction"]["fields"]}

    def pick(k: str, base: str) -> str:
        return fields[k]["flyer"] if flyer and key == w.disputed_project else base

    start = min(u["price"] for u in p["units"])
    rows = [
        ["Location", f"{p['locality']}, {p['city']}"],
        ["Developer", w.entity(key)["name"]],
        ["RERA registration", p["rera"]],
        ["Launch", p["launch"]],
        ["Possession", pick("possession", p["possession"])],
    ]
    if p["towers"]:
        rows.append(["Towers", str(p["towers"])])
    rows += [
        ["Total homes", pick("villas", str(p["total_units"]))],
        ["Land area", pick("land", f"{fnum(p['land_acres'])} acres")],
        ["Clubhouse area", pick("clubhouse", f"{p['clubhouse_sqft']:,} sq ft")],
        ["Parking per home", pick("parking", str(p["parking_per_home"]))],
        ["Nearest hospital", f"{p['hospital']['name']}, {fnum(p['hospital']['km'])} km"],
        ["Starting price", pick("starting_price", f"INR {fnum(start)} lakh")],
    ]
    return rows


def render_brochure(w: World, key: str, out: Path) -> None:
    from reportlab.platypus import PageBreak, Paragraph, Spacer

    st = _pdf_styles()
    p = w.projects[key]
    ent = w.entity(key)
    story = [
        Paragraph(escape(w.title(key)), st["title"]),
        Paragraph(f"A residential community by {escape(ent['name'])}", st["sub"]),
        Paragraph(
            f"{escape(p['name'])} is a gated community in {escape(p['locality'])}, "
            f"{escape(p['city'])}, designed around open courtyards, shaded walkways and "
            "homes that face the greenery.",
            st["body"],
        ),
        Spacer(1, 8),
        Paragraph("Project overview", st["h2"]),
        _grid(_overview_rows(w, key), [150, 330], header=False),
        PageBreak(),
        Paragraph("Amenities", st["h2"]),
        Paragraph(
            f"Residents enjoy {AMEN_BLURB[p['signature']]}, along with the facilities below.",
            st["body"],
        ),
    ]
    for a in [p["signature"], *p["amenities"]]:
        story.append(Paragraph(f"&bull; {escape(a[0].upper() + a[1:])}", st["body"]))
    story += [
        Spacer(1, 6),
        Paragraph("Location advantages", st["h2"]),
        Paragraph(
            f"{escape(p['name'])} sits close to arterial roads, offices, shopping streets and "
            f"day-to-day services in {escape(p['locality'])}. The nearest hospital is listed in "
            "the project overview.",
            st["body"],
        ),
        Paragraph(
            "Distances are measured by road from the project gate and may vary with traffic.",
            st["body"],
        ),
        _fill_to_bottom(40 + 22 * (1 + ROWS_ON_FIRST_PAGE)),
        Paragraph("Unit types and prices", st["h2"]),
    ]
    data = [["Unit type", "Carpet area (sq ft)", "Base price (INR lakh)", "Units available"]]
    for u in p["units"]:
        data.append([u["type"], str(u["area"]), fnum(u["price"]), str(u["available"])])
    story += [
        _grid(data, [150, 110, 120, 100]),
        Spacer(1, 10),
        Paragraph(
            "Base prices are in INR lakh and exclude taxes and registration charges. Please "
            "ask the sales team for the latest price list.",
            st["body"],
        ),
    ]
    _build_pdf(out, f"Corvane Developers | {w.title(key)}", story)


def render_flyer(w: World, out: Path) -> None:
    from reportlab.platypus import Paragraph, Spacer

    key = w.disputed_project
    st = _pdf_styles()
    keep = {
        "Possession",
        "Total homes",
        "Land area",
        "Clubhouse area",
        "Parking per home",
        "Starting price",
    }
    rows = [r for r in _overview_rows(w, key, flyer=True) if r[0] in keep]
    story = [
        Paragraph("Lakeside Villas, Hyderabad", st["title"]),
        Paragraph("Launch flyer", st["sub"]),
        Paragraph(
            "Villas on the edge of the water in Gandipet. Book a visit to see the show villa.",
            st["body"],
        ),
        Spacer(1, 8),
        Paragraph("At a glance", st["h2"]),
        _grid(rows, [150, 330], header=False),
    ]
    _build_pdf(out, "Corvane Developers | Lakeside Villas launch flyer", story)


def render_amendment(w: World, out: Path) -> None:
    from reportlab.platypus import Paragraph, Spacer

    a = w.d["amendment"]
    st = _pdf_styles()
    story = [
        Paragraph(f"Price Revision Notice {escape(a['ref'])}", st["title"]),
        Paragraph(f"Issued on {human_date(a['issued'])} by Corvane Developers", st["sub"]),
        Paragraph(
            f"The prices below supersede the prices in {escape(a['supersedes'])} with effect "
            "from the date shown against each project. Prices that are not listed here are "
            "unchanged.",
            st["body"],
        ),
        Spacer(1, 6),
    ]
    data = [
        [
            "Project",
            "Unit type",
            "Earlier price (INR lakh)",
            "Revised price (INR lakh)",
            "Effective from",
        ]
    ]
    for c in a["changes"]:
        key = c["project"]
        data.append(
            [
                w.title(key),
                c["type"],
                fnum(w.unit(key, c["type"])["price"]),
                fnum(c["new_price"]),
                human_date(w.effective_iso(key)),
            ]
        )
    story.append(_grid(data, [105, 75, 95, 95, 90]))
    _build_pdf(out, f"Corvane Developers | Price Revision Notice {a['ref']}", story)


# ---------------------------------------------------------------- XLSX / DOCX


def _fix_core_times(xml: bytes) -> bytes:
    """Pin created/modified in core.xml: openpyxl stamps `modified` with the wall clock on save."""
    stamp = FIXED_TIME.strftime("%Y-%m-%dT%H:%M:%SZ")
    text = re.sub(
        r"(<dcterms:(?:created|modified)[^>]*>)[^<]*(</dcterms:(?:created|modified)>)",
        lambda m: f"{m.group(1)}{stamp}{m.group(2)}",
        xml.decode("utf-8"),
    )
    return text.encode("utf-8")


def _rezip(data: bytes) -> bytes:
    """Rewrite a zip with a fixed timestamp on every entry."""
    src = zipfile.ZipFile(io.BytesIO(data))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            zi = zipfile.ZipInfo(info.filename, ZIP_TIME)
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = info.external_attr
            data = src.read(info.filename)
            if info.filename == "docProps/core.xml":
                data = _fix_core_times(data)
            dst.writestr(zi, data)
    return buf.getvalue()


def _num(v: float) -> float | int:
    return int(v) if float(v).is_integer() else v


def _save_workbook(wb, out: Path) -> None:
    wb.properties.created = FIXED_TIME
    wb.properties.modified = FIXED_TIME
    wb.properties.creator = "Corvane Developers"
    buf = io.BytesIO()
    wb.save(buf)
    out.write_bytes(_rezip(buf.getvalue()))


def render_price_list(w: World, out: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    about = wb.active
    about.title = "About"
    about.append(["Item", "Value"])
    about.append(["Price list", w.d["price_list"]["ref"]])
    about.append(["Issued", w.d["price_list"]["issued"]])
    about.append(["Currency", "Base prices in INR lakh"])
    for key, p in w.projects.items():
        ws = wb.create_sheet(w.label(key))
        ws.append(
            ["Unit type", "Carpet area (sq ft)", "Base price (INR lakh)", "Price per sq ft (INR)"]
        )
        for u in p["units"]:
            ws.append(
                [u["type"], u["area"], _num(u["price"]), price_per_sqft(u["price"], u["area"])]
            )
    _save_workbook(wb, out)


def render_people(w: World, out: Path) -> None:
    from openpyxl import Workbook

    from .world import email_for

    wb = Workbook()
    lead = wb.active
    lead.title = "Leadership"
    lead.append(["Name", "Role", "Email"])
    for person in w.d["leadership"]:
        lead.append([person["name"], person["role"], person["email"]])
    teams = wb.create_sheet("Project Teams")
    teams.append(["Project", "Role", "Name", "Email"])
    for key, p in w.projects.items():
        teams.append([w.label(key), "Project Head", p["head"], email_for(p["head"])])
        teams.append(
            [w.label(key), "Sales Manager", p["sales_manager"], email_for(p["sales_manager"])]
        )
    _save_workbook(wb, out)


def _new_doc():
    from docx import Document

    doc = Document()
    cp = doc.core_properties
    cp.author = "Corvane Developers"
    cp.last_modified_by = "Corvane Developers"
    cp.created = FIXED_TIME
    cp.modified = FIXED_TIME
    cp.last_printed = FIXED_TIME
    cp.revision = 1
    return doc


def _save_doc(doc, out: Path) -> None:
    buf = io.BytesIO()
    doc.save(buf)
    out.write_bytes(_rezip(buf.getvalue()))


def _doc_table(doc, rows: list[list[str]]) -> None:
    table = doc.add_table(rows=len(rows), cols=len(rows[0]))
    table.style = "Table Grid"
    for i, row in enumerate(rows):
        for j, val in enumerate(row):
            table.cell(i, j).text = val


def render_company_profile(w: World, out: Path) -> None:
    c = w.d["company"]
    doc = _new_doc()
    doc.core_properties.title = "Company profile"
    doc.add_heading("Corvane Developers: Company Profile", 1)
    doc.add_heading("About the company", 2)
    doc.add_paragraph(
        f"Corvane Developers was founded in {c['founded']} and is headquartered in "
        f"{c['headquarters']}. The registered office is {c['registered_office']}."
    )
    doc.add_paragraph(
        f"The company has {c['employees']} employees and builds homes in six cities. "
        f"The customer helpline is {c['helpline']}."
    )
    doc.add_heading("Leadership", 2)
    _doc_table(doc, [["Name", "Role"]] + [[p["name"], p["role"]] for p in w.d["leadership"]])
    doc.add_heading("Group companies", 2)
    doc.add_paragraph("Each project is developed by one of the group companies below.")
    rows = [["Company", "Director", "City", "Incorporated"]]
    for e in w.d["entities"].values():
        rows.append([e["name"], e["director"], e["city"], str(e["incorporated"])])
    _doc_table(doc, rows)
    _save_doc(doc, out)


def render_leave_policy(w: World, out: Path) -> None:
    lv = w.d["policies"]["leave"]
    doc = _new_doc()
    doc.core_properties.title = "Leave and Attendance Policy"
    doc.add_heading("Leave and Attendance Policy", 1)
    doc.add_heading("Annual leave", 2)
    doc.add_paragraph(
        f"Every employee gets {lv['annual_days']} days of annual leave per year. Up to "
        f"{lv['carry_forward_days']} unused days can be carried forward to the next year."
    )
    doc.add_heading("Sick leave", 2)
    doc.add_paragraph(
        f"Every employee gets {lv['sick_days']} days of paid sick leave per year. A medical "
        "certificate is needed for more than three days in a row."
    )
    doc.add_heading("Probation and notice", 2)
    doc.add_paragraph(
        f"The probation period is {lv['probation_months']} months. After confirmation, the "
        f"notice period is {lv['notice_days']} days."
    )
    _save_doc(doc, out)


def render_refund_policy(w: World, out: Path) -> None:
    r = w.d["policies"]["refund"]
    doc = _new_doc()
    doc.core_properties.title = "Booking Cancellation and Refund Policy"
    doc.add_heading("Booking Cancellation and Refund Policy", 1)
    doc.add_heading("Booking amount", 2)
    doc.add_paragraph(
        f"The booking amount is {r['booking_pct']} per cent of the base price of the home."
    )
    doc.add_heading("Cancellation within the free window", 2)
    doc.add_paragraph(
        f"If a buyer cancels within {r['full_refund_days']} days of booking, the booking "
        f"amount is refunded in full, less a processing fee of {r['processing_fee']}."
    )
    doc.add_heading("Cancellation after the free window", 2)
    doc.add_paragraph(
        f"If a buyer cancels after {r['full_refund_days']} days, {r['forfeit_pct']} per cent "
        "of the base price is forfeited and the rest of the amount paid is refunded."
    )
    doc.add_heading("Refund timeline", 2)
    doc.add_paragraph(
        f"Refunds are paid within {r['refund_days']} days of the cancellation request."
    )
    _save_doc(doc, out)


# ---------------------------------------------------------------- Markdown / HTML


def render_site_visit(w: World, out: Path) -> None:
    s = w.d["policies"]["site_visit"]
    out.write_text(
        "# Site Visit Policy\n\n"
        "## Visiting hours\n\n"
        f"Sites are open for visits from {s['hours']}, {s['days']}.\n\n"
        "## Booking a visit\n\n"
        f"Book a visit at least {s['advance_hours']} hours in advance. A slot admits at most "
        f"{s['max_visitors']} visitors.\n\n"
        "## Free pickup\n\n"
        f"Free cab pickup is offered within {s['pickup_km']} km of the site.\n",
        encoding="utf-8",
    )


def render_brokerage(w: World, out: Path) -> None:
    b = w.d["policies"]["brokerage"]
    lines = [
        "# Channel Partner Brokerage Policy",
        "",
        "## Brokerage rates",
        "",
        "Brokerage is a percentage of the base price of the home sold.",
        "",
        "| City | Brokerage |",
        "|---|---|",
    ]
    lines += [f"| {city} | {fnum(rate)}% |" for city, rate in b["rates"].items()]
    pay = f"Brokerage is paid within {b['payment_days']} days of the registration of the sale agreement."
    lines += ["", "## Payment", "", pay, ""]
    out.write_text("\n".join(lines), encoding="utf-8")


def render_expenses(w: World, out: Path) -> None:
    e = w.d["policies"]["expenses"]
    out.write_text(
        "# Expense Approval Policy\n\n"
        "## Approval limits\n\n"
        f"Expenses up to {e['project_head_limit']} are approved by the project head. Expenses "
        f"above that, up to {e['cfo_limit']}, are approved by the Chief Financial Officer. "
        "Anything higher needs the Chief Executive Officer.\n\n"
        "## Receipts\n\n"
        f"Receipts must be submitted within {e['receipts_days']} days of the expense.\n",
        encoding="utf-8",
    )


def render_loans(w: World, out: Path) -> None:
    lines = [
        "# Home Loan Partners",
        "",
        "## Partner banks",
        "",
        "Corvane Developers works with the banks below for buyers' home loans.",
        "",
        "| Bank | Maximum loan-to-value | Processing fee |",
        "|---|---|---|",
    ]
    for b in w.d["policies"]["loans"]["banks"]:
        lines.append(f"| {b['name']} | {b['ltv_pct']}% | {fnum(b['fee_pct'])}% |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _html_page(title: str, body: str) -> str:
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{escape(title)}</title>\n</head>\n<body>\n{body}\n</body>\n</html>\n"
    )


def render_press_mumbai(w: World, out: Path) -> None:
    pr = w.d["press"]["mumbai_launch"]
    p = w.projects["skyline_mumbai"]
    body = (
        "<h1>Corvane Developers launches Skyline Heights in Mumbai</h1>\n"
        "<h2>Launch event</h2>\n"
        f"<p>{escape(w.entity('skyline_mumbai')['name'])} launched Skyline Heights in "
        f"{escape(p['locality'])}, Mumbai, on {pr['date']} at the {escape(pr['venue'])}. "
        f"The chief guest was {escape(pr['chief_guest'])}.</p>\n"
        "<h2>The offering</h2>\n"
        f"<p>{pr['launch_units']} homes were opened for booking at the launch. The project "
        f"has {p['towers']} towers.</p>"
    )
    out.write_text(_html_page("Skyline Heights Mumbai launch", body), encoding="utf-8")


def render_press_kochi(w: World, out: Path) -> None:
    pr = w.d["press"]["kochi_topout"]
    body = (
        "<h1>Palm Grove in Kochi reaches a construction milestone</h1>\n"
        "<h2>Milestone</h2>\n"
        f"<p>On {pr['date']}, {escape(w.entity('palm_kochi')['name'])} completed the topping "
        f"out of {pr['tower']} at Palm Grove in Kochi, at {pr['floors']} floors.</p>\n"
        "<h2>Ceremony</h2>\n"
        f"<p>{escape(pr['guest'])} marked the occasion with the site team.</p>"
    )
    out.write_text(_html_page("Palm Grove Kochi milestone", body), encoding="utf-8")


# ---------------------------------------------------------------- scanned page


def notice_lines(w: World) -> list[str]:
    n = w.d["scanned_notice"]
    return [
        "CORVANE DEVELOPERS",
        "Possession Handover Circular - Palm Grove, Goa",
        "",
        f"Handover begins on {n['handover_start']}.",
        f"Venue: {n['venue']}",
        f"Bring a {n['documents']}.",
        f"Each handover slot lasts {n['slot_minutes']} minutes.",
        f"Helpdesk: {n['helpdesk']}",
    ]


def render_scan(w: World, out: Path, truth_dir: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    lines = notice_lines(w)
    rng = random.Random(SEED)
    img = Image.new("L", (1240, 700), 255)
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=36)
    y = 60
    for line in lines:
        draw.text((70, y), line, font=font, fill=20)
        y += 70
    img = img.rotate(0.8, resample=Image.Resampling.BILINEAR, fillcolor=255)
    px = img.load()
    for _ in range(2500):  # light speckle, like a photocopy
        x, yy = rng.randrange(img.width), rng.randrange(img.height)
        px[x, yy] = rng.randrange(150, 230)
    img.save(out, format="PNG", optimize=False)
    truth_dir.mkdir(parents=True, exist_ok=True)
    (truth_dir / f"{out.name}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- driver


def render_all(w: World, out_dir: Path) -> list[str]:
    """Render every document into out_dir/documents; return the file names."""
    docs = out_dir / DOCS_SUBDIR
    docs.mkdir(parents=True, exist_ok=True)
    for key in w.projects:
        render_brochure(w, key, docs / w.brochure_file(key))
    render_flyer(w, docs / w.flyer_file)
    render_amendment(w, docs / w.amendment_file)
    render_price_list(w, docs / "price_list_2026.xlsx")
    render_people(w, docs / "people_directory.xlsx")
    render_company_profile(w, docs / "company_profile.docx")
    render_leave_policy(w, docs / "leave_policy.docx")
    render_refund_policy(w, docs / "cancellation_refund_policy.docx")
    render_site_visit(w, docs / "site_visit_policy.md")
    render_brokerage(w, docs / "brokerage_policy.md")
    render_expenses(w, docs / "expense_policy.md")
    render_loans(w, docs / "home_loan_partners.md")
    render_press_mumbai(w, docs / "press_release_skyline_mumbai_launch.html")
    render_press_kochi(w, docs / "press_release_palm_kochi_topout.html")
    render_scan(w, docs / "scanned_handover_circular.png", out_dir / TRUTH_SUBDIR)
    return sorted(p.name for p in docs.iterdir())
