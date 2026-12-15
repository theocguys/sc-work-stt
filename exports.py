"""Exports reflect edits, local speaker labels, task state and warnings."""

import html
import io
import json
import threading

LABELS = {
    "actions": "Action items",
    "decisions": "Decisions",
    "details": "Meeting notes",
    "dates": "Dates & deadlines",
    "followups": "Follow-up reminders",
    "ideas": "Ideas & opportunities",
    "people": "People",
    "companies": "Companies",
    "projects": "Projects",
    "tags": "Topics",
    "categories": "Categories",
}
FORMATS = {
    "srt": "application/x-subrip",
    "json": "application/json",
    "md": "text/markdown",
    "txt": "text/plain",
    "pdf": "application/pdf",
}


def timestamp(seconds, ms=False):
    value = round(1000 * seconds)
    h, value = divmod(value, 3600000)
    m, value = divmod(value, 60000)
    s, value = divmod(value, 1000)
    return f"{h:02}:{m:02}:{s:02}" + (f",{value:03}" if ms else "")


def speaker(t, s):
    return t["speakers"].get(s["speaker"], s["speaker"])


def lines(t):
    yield "title", t["title"] or t["filename"]
    yield (
        "meta",
        t["recorded"].replace("T", " ")
        + "   /   "
        + timestamp(t["duration"])
        + "   /   "
        + t["lang"].upper(),
    )
    if t["warning"]:
        yield "note", t["warning"]
    yield (
        "meta",
        "Machine-generated notes and estimated speakers. Check the original before relying on details.",
    )
    yield "heading", "Summary"
    yield "text", t["notes"].get("summary", "Processing")
    for key, title in LABELS.items():
        if not t["notes"].get(key):
            continue
        yield "heading", title
        for num, text in enumerate(t["notes"][key]):
            check = ("[x] " if num in t["checked"] else "[ ] ") if key == "actions" else ""
            yield "item", check + text
    yield "heading", "Transcript"
    for s in t["segments"]:
        yield "speech", timestamp(s["start"]) + "   " + speaker(t, s) + "   " + s["text"]
    yield "meta", t["filename"] + "   /   SHA-256 " + t["id"]


PDF_LOCK = threading.Lock()


def pdf(t):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate

    with PDF_LOCK:
        for name, file in [("Book", "Arial"), ("Head", "Arial Bold")]:
            if name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(
                    TTFont(name, "/System/Library/Fonts/Supplemental/" + file + ".ttf")
                )
        out = io.BytesIO()
        doc = SimpleDocTemplate(
            out,
            pagesize=A4,
            rightMargin=52,
            leftMargin=52,
            topMargin=55,
            bottomMargin=55,
            title=t["title"],
            author="Work Archive",
        )
        flow = []
        for kind, text in lines(t):
            heading = kind in ("title", "heading")
            size = {"title": 23, "heading": 14, "meta": 8, "speech": 10}.get(kind, 11)
            style = ParagraphStyle(
                kind,
                fontName="Head" if heading else "Book",
                fontSize=size,
                leading=size * 1.45,
                spaceAfter=6,
                spaceBefore=9 if heading else 0,
                keepWithNext=heading,
                textColor=HexColor("#1D544B" if heading else "#596863" if kind == "meta" else "#1F2826"),
                leftIndent=12 if kind == "item" else 0,
            )
            flow.append(Paragraph(("•  " if kind == "item" else "") + html.escape(text), style))

        def footer(canvas, doc):
            canvas.setFont("Book", 8)
            canvas.setFillColor(HexColor("#596863"))
            canvas.drawString(56, 29, "WORK ARCHIVE     /     LOCAL COPY")
            canvas.drawRightString(A4[0] - 56, 29, str(doc.page))

        doc.build(flow, onFirstPage=footer, onLaterPages=footer)
        return out.getvalue()


def render(t, fmt):
    if fmt == "pdf":
        return pdf(t)
    if fmt == "srt":
        return "".join(
            f"{n}\n{timestamp(s['start'], True)} --> {timestamp(s['end'], True)}\n{speaker(t, s)}: {s['text']}\n\n"
            for n, s in enumerate(t["segments"], 1)
        ).encode()
    if fmt == "json":
        return json.dumps(t, indent=2, ensure_ascii=False).encode()
    prefix = {"title": "# ", "heading": "## ", "item": "- "} if fmt == "md" else {"item": "- "}
    return "".join(
        prefix.get(kind, "") + text + ("\n" if kind == "item" else "\n\n") for kind, text in lines(t)
    ).encode()
