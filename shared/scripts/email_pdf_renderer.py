"""Render a checksum-verified archived RFC822 email as an attorney-readable PDF.

This is a convenience copy; the original .eml remains the source of record.
"""
from __future__ import annotations

from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
import textwrap

from reportlab.pdfgen.canvas import Canvas


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style'}:
            self.skip += 1
        elif not self.skip and tag in {'br', 'p', 'div', 'li', 'tr', 'h1', 'h2', 'h3'}:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in {'script', 'style'}:
            self.skip = max(0, self.skip - 1)
        elif not self.skip and tag in {'p', 'div', 'li', 'tr', 'h1', 'h2', 'h3'}:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def _part_text(part):
    try:
        content = part.get_content()
        return content if isinstance(content, str) else ''
    except (LookupError, UnicodeError, ValueError, TypeError):
        return (part.get_payload(decode=True) or b'').decode('utf-8', 'replace')


def message_text(msg):
    parts = list(msg.walk()) if msg.is_multipart() else [msg]
    for kind in ('text/plain', 'text/html'):
        texts = []
        for part in parts:
            if part.get_content_type() != kind or part.get_content_disposition() == 'attachment':
                continue
            value = _part_text(part)
            if kind == 'text/html':
                converter = _HTMLText()
                converter.feed(value)
                value = ''.join(converter.parts)
            if value.strip():
                texts.append(value)
        if texts:
            return '\n\n'.join(texts)
    return '(No readable text body in the archived message.)'


def render_email_pdf(eml_path, pdf_path, heading='Evidence - email print copy'):
    """Render a MIME email into a paginated PDF, without altering the source."""
    eml_path, pdf_path = Path(eml_path), Path(pdf_path)
    with eml_path.open('rb') as stream:
        msg = BytesParser(policy=policy.default).parse(stream)
    attachments = [str(p.get_filename()) for p in msg.walk() if p.get_filename()]
    headers = [(key, str(msg.get(key, '(not supplied)')))
               for key in ('Date', 'From', 'To', 'Cc', 'Bcc', 'Reply-To', 'Subject', 'Message-ID')]
    body = message_text(msg).replace('\r\n', '\n').replace('\r', '\n').replace('\x00', '')
    def display(value):
        return value.encode('latin-1', errors='replace').decode('latin-1')
    lines = ['ORIGINAL EMAIL — READABLE COPY',
             'The .eml file retains the original MIME headers, body and provenance.', '']
    for key, value in headers:
        lines.extend(textwrap.wrap(display(key + ': ' + value), width=94,
                                   break_long_words=True, replace_whitespace=False) or [''])
    lines += ['', 'MESSAGE BODY', '']
    for raw in body.splitlines():
        lines.extend(textwrap.wrap(display(raw.expandtabs(4)), width=101,
                                   break_long_words=True, replace_whitespace=False,
                                   drop_whitespace=False) if raw else [''])
    lines += ['', 'ATTACHMENTS', '']
    if attachments:
        for name in attachments:
            lines.extend(textwrap.wrap(display(name), width=100) or [''])
    else:
        lines.append('(No named attachments)')
    pages, y = [], 0
    for line in lines:
        if not pages or y > 753:
            pages.append([])
            y = 49
        pages[-1].append((y, line))
        y += 11.5
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Canvas(str(pdf_path), pagesize=(612, 792), pageCompression=1, invariant=1)
    for number, rows in enumerate(pages, 1):
        canvas.setFont('Helvetica', 8)
        canvas.setFillColorRGB(0.35, 0.35, 0.35)
        canvas.drawString(45, 792 - 27, heading)
        canvas.setFillColorRGB(0, 0, 0)
        canvas.setFont('Courier', 9)
        for top, line in rows:
            canvas.drawString(45, 792 - top, line)
        canvas.setFont('Helvetica', 7)
        canvas.drawString(45, 792 - 776, f'Page {number} of {len(pages)} | Original: {eml_path.name}')
        canvas.showPage()
    canvas.save()
    if not pdf_path.is_file() or pdf_path.stat().st_size < 100:
        raise ValueError('Email PDF rendering failed: ' + str(pdf_path))
    return pdf_path
