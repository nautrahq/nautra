# SPDX-License-Identifier: Apache-2.0
"""Regenerate the Nautra brand images from the designer's files in source/.

    pip install pillow pypdfium2
    python3 docs/assets/brand/build.py

source/nautra-brand.pdf holds every form of the logo as vectors, one to a
page; nothing here redraws or recolours it. Outputs, next to this file:
    nautra-symbol.svg / -dark.svg               the symbol as vectors, for any size
    nautra-symbol.png / -dark.png               transparent symbol, 1024x1024
    nautra-symbol-small.png                     the form for under 40 px, 1024x1024
    nautra-logo-horizontal.png / -dark.png      symbol + wordmark, transparent
    nautra-cover.png / -dark.png                README header, 1440x606
    nautra-ogp.png                              social preview, 1200x630
    nautra-avatar.png                           GitHub organization picture, 512x512
"""
import ctypes
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdf_c
from PIL import Image

HERE = Path(__file__).resolve().parent
SOURCE = HERE / "source"

# Pages of nautra-brand.pdf.
SYMBOL, SYMBOL_DARK, SYMBOL_SMALL = 1, 2, 5
HORIZONTAL, HORIZONTAL_DARK = 6, 7
COVER, COVER_DARK = 13, 14


def page(pdf, number, width):
    """One page on a transparent ground, `width` pixels across."""
    p = pdf[number - 1]
    return p.render(scale=width / p.get_width(), fill_color=(0, 0, 0, 0),
                    rev_byteorder=True).to_pil().convert("RGBA")


def cropped(im):
    return im.crop(im.getchannel("A").getbbox())


def squared(im, side, share):
    """The artwork centred on a transparent square, filling `share` of it."""
    k = side * share / max(im.size)
    im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
    sq = Image.new("RGBA", (side, side))
    sq.alpha_composite(im, ((side - im.width) // 2, (side - im.height) // 2))
    return sq


def vectors(pdf, number):
    """The filled paths of one page, as an SVG with the clear edge `squared` leaves."""
    p = pdf[number - 1]
    shapes, xs, ys = [], [], []
    for item in p.get_objects(filter=[pdf_c.FPDF_PAGEOBJ_PATH], max_depth=8):
        fill, stroke = ctypes.c_int(), ctypes.c_int()
        pdf_c.FPDFPath_GetDrawMode(item, fill, stroke)
        if not fill.value:
            continue
        if stroke.value:
            raise SystemExit(f"page {number}: a stroked path, which this does not carry over")
        r, g, b, a = (ctypes.c_uint() for _ in range(4))
        pdf_c.FPDFPageObj_GetFillColor(item, r, g, b, a)
        m = item.get_matrix()
        d, points = [], []
        for i in range(pdf_c.FPDFPath_CountSegments(item)):
            segment = pdf_c.FPDFPath_GetPathSegment(item, i)
            x, y = ctypes.c_float(), ctypes.c_float()
            pdf_c.FPDFPathSegment_GetPoint(segment, x, y)
            px, py = m.on_point(x.value, y.value)
            at = (px, p.get_height() - py)
            xs.append(at[0])
            ys.append(at[1])
            points.append(f"{at[0]:.2f} {at[1]:.2f}")
            kind = pdf_c.FPDFPathSegment_GetType(segment)
            if kind == pdf_c.FPDF_SEGMENT_BEZIERTO:
                if len(points) == 3:
                    d.append("C" + " ".join(points))
                    points = []
            else:
                d.append(("M" if kind == pdf_c.FPDF_SEGMENT_MOVETO else "L") + points.pop())
            if pdf_c.FPDFPathSegment_GetClose(segment):
                d.append("Z")
        rule = ' fill-rule="evenodd"' if fill.value == pdf_c.FPDF_FILLMODE_ALTERNATE else ""
        shapes.append(f'<path fill="#{r.value:02X}{g.value:02X}{b.value:02X}"{rule} d="{"".join(d)}"/>')
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    side = max(w, h) / 0.9
    box = f"{min(xs) - (side - w) / 2:.2f} {min(ys) - (side - h) / 2:.2f} {side:.2f} {side:.2f}"
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="1024" viewBox="{box}">' + "".join(shapes) + "</svg>\n"


def save(im, name):
    im.save(HERE / name, optimize=True)


def main():
    pdf = pdfium.PdfDocument(SOURCE / "nautra-brand.pdf")
    for number, name in ((SYMBOL, "nautra-symbol"), (SYMBOL_DARK, "nautra-symbol-dark"),
                         (SYMBOL_SMALL, "nautra-symbol-small")):
        save(squared(cropped(page(pdf, number, 2048)), 1024, 0.9), f"{name}.png")
        if number != SYMBOL_SMALL:
            (HERE / f"{name}.svg").write_text(vectors(pdf, number))
    for number, name in ((HORIZONTAL, "nautra-logo-horizontal"),
                         (HORIZONTAL_DARK, "nautra-logo-horizontal-dark")):
        logo = cropped(page(pdf, number, 4096))
        save(logo.resize((round(logo.width * 512 / logo.height), 512), Image.LANCZOS), f"{name}.png")
    for number, name in ((COVER, "nautra-cover"), (COVER_DARK, "nautra-cover-dark")):
        save(page(pdf, number, 2880).convert("RGB").resize((1440, 606), Image.LANCZOS), f"{name}.png")
    # The social preview is the designer's own file, as it is.
    save(Image.open(SOURCE / "og-image.png").convert("RGB"), "nautra-ogp.png")
    # Opaque: a transparent symbol sinks into a dark page.
    white = Image.new("RGBA", (1024, 1024), "white")
    white.alpha_composite(squared(cropped(page(pdf, SYMBOL, 2048)), 1024, 0.74))
    save(white.convert("RGB").resize((512, 512), Image.LANCZOS), "nautra-avatar.png")


if __name__ == "__main__":
    main()
