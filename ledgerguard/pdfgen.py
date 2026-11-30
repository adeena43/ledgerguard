"""Tiny PDF writer on top of reportlab.

Every visual line is drawn with ONE drawString call, so pypdf extracts it back as one line.
That makes page + text-span citations easy to verify later (Observer, Step 9).
"""
from __future__ import annotations

from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas


class PdfWriter:
    def __init__(self, path: Path, title: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.c = canvas.Canvas(str(self.path), pagesize=A4)
        self.c.setTitle(title)
        self.w, self.h = A4
        self.margin = 56
        self.y = self.h - self.margin
        self.page = 1

    # ---------------------------------------------------------------- layout
    def _need(self, height: float) -> None:
        if self.y - height < self.margin + 24:
            self.new_page()

    def _footer(self) -> None:
        self.c.setFont("Helvetica", 8)
        self.c.setFillGray(0.45)
        self.c.drawString(self.margin, 30, f"Page {self.page}")
        self.c.setFillGray(0)

    def new_page(self) -> None:
        self._footer()
        self.c.showPage()
        self.page += 1
        self.y = self.h - self.margin

    def space(self, h: float = 8) -> None:
        self.y -= h

    # ---------------------------------------------------------------- content
    def text(self, s: str, font: str = "Helvetica", size: float = 10, gap: float = 4,
             gray: float = 0.0) -> None:
        for line in simpleSplit(s, font, size, self.w - 2 * self.margin) or [""]:
            self._need(size + gap)
            self.c.setFont(font, size)
            self.c.setFillGray(gray)
            self.c.drawString(self.margin, self.y - size, line)
            self.y -= size + gap
        self.c.setFillGray(0)

    def title(self, s: str) -> None:
        self.text(s, "Helvetica-Bold", 16, gap=8)

    def heading(self, s: str) -> None:
        self.space(6)
        self.text(s, "Helvetica-Bold", 11.5, gap=5)

    def bold(self, s: str) -> None:
        self.text(s, "Helvetica-Bold", 10)

    def mono(self, s: str) -> None:
        """Fixed-width line drawn as-is (no wrapping, padding spaces kept). Keep <= 88 characters."""
        size, gap = 8.5, 3.5
        self._need(size + gap)
        self.c.setFont("Courier", size)
        self.c.drawString(self.margin, self.y - size, s)
        self.y -= size + gap

    def row(self, cols: list, widths: list[int], right: set[int] = frozenset()) -> None:
        """Table row with ' | ' between columns, so text extraction keeps columns unambiguous."""
        cells = [(str(c)[:w].rjust(w) if i in right else str(c)[:w].ljust(w))
                 for i, (c, w) in enumerate(zip(cols, widths))]
        self.mono(" | ".join(cells))

    def fine_print(self, s: str) -> None:
        """Tiny light-grey text: still extractable, easy for a human to miss (used for injection cases)."""
        self.text(s, "Helvetica", 4.5, gap=1.5, gray=0.82)

    def save(self) -> Path:
        self._footer()
        self.c.save()
        return self.path
