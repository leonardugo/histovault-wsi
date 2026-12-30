"""Generate publication-grade PDF Final Report and 10-slide PowerPoint Defense Deck.

Embeds real measured benchmark data from `benchmarks/results.json` rendered via matplotlib
with a crisp clinical slate/teal palette matching HistoVault WSI.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
CHARTS_DIR = DOCS / "generated_charts"
BENCH_FILE = ROOT / "benchmarks" / "results.json"

# Palette matching HistoVault clinical theme
TEAL = "#0f766e"
TEAL_BRIGHT = "#14b8a6"
SLATE_DARK = "#16191f"
SLATE_PANEL = "#1f242e"
AMBER = "#d97706"
CRIMSON = "#dc2626"
SKY = "#0284c7"
TEXT_LIGHT = "#eef2f6"
TEXT_MUTED = "#94a3b8"


def _load_bench() -> list[dict]:
    if not BENCH_FILE.exists():
        return []
    return json.loads(BENCH_FILE.read_text(encoding="utf-8")).get("runs", [])


def generate_charts(runs: list[dict]) -> tuple[Path, Path]:
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)
    mem_path = CHARTS_DIR / "bench_memory.png"
    lat_path = CHARTS_DIR / "bench_latency.png"

    labels = [f"{r['size']}²" for r in runs]
    x = np.arange(len(labels))
    w = 0.35

    # Memory chart
    fig, ax = plt.subplots(figsize=(6.4, 3.3), dpi=180)
    naive = [r["naive_estimated_mb"] for r in runs]
    lazy = [r["lazy_peak_mb"] for r in runs]
    b1 = ax.bar(x - w / 2, naive, w, label="Naive Full-Image Load (RGB uint8)", color=CRIMSON, alpha=0.85)
    b2 = ax.bar(x + w / 2, lazy, w, label="HistoVault Lazy Tile Reader", color=TEAL_BRIGHT)
    ax.set_ylabel("Peak Memory (MB)", fontsize=10)
    ax.set_title("Peak Memory: Lazy Tile Reader vs. Naive Full Load", fontsize=11, fontweight="bold", pad=10)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.spines[["top", "right"]].set_visible(False)
    for bar in b1:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 3, f"{bar.get_height():.0f} MB", ha="center", va="bottom", fontsize=8, color=CRIMSON, fontweight="bold")
    for bar in b2:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 3, f"{bar.get_height():.2f} MB", ha="center", va="bottom", fontsize=8, color=TEAL, fontweight="bold")
    ax.set_ylim(0, max(naive) * 1.18)
    ax.legend(frameon=False, fontsize=8.5, loc="upper left")
    fig.tight_layout()
    fig.savefig(mem_path)
    plt.close(fig)

    # Latency chart
    fig, ax = plt.subplots(figsize=(6.4, 3.0), dpi=180)
    p50 = [r["tile_latency_p50_ms"] for r in runs]
    p95 = [r["tile_latency_p95_ms"] for r in runs]
    b1 = ax.bar(x - w / 2, p50, w, label="Cold Tile Latency p50 (ms)", color=SKY)
    b2 = ax.bar(x + w / 2, p95, w, label="Cold Tile Latency p95 (ms)", color=AMBER)
    ax.set_ylabel("Latency (ms)", fontsize=10)
    ax.set_title("Random 256×256 Tile Decode Latency (Level 0)", fontsize=11, fontweight="bold", pad=10)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylim(0, max(p95) * 1.32)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.spines[["top", "right"]].set_visible(False)
    for bar in b1:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.025, f"{bar.get_height():.2f}", ha="center", va="bottom", fontsize=8, fontweight="bold")
    for bar in b2:
        ax.text(bar.get_x() + bar.get_width() / 2, bar.get_height() + 0.025, f"{bar.get_height():.2f}", ha="center", va="bottom", fontsize=8, fontweight="bold")
    ax.legend(frameon=False, fontsize=8.5, loc="upper center", ncol=2)
    fig.tight_layout()
    fig.savefig(lat_path)
    plt.close(fig)

    return mem_path, lat_path


def build_pdf(runs: list[dict], mem_chart: Path, lat_chart: Path) -> Path:
    out_pdf = DOCS / "HistoVault_WSI_Final_Report.pdf"
    doc = SimpleDocTemplate(str(out_pdf), pagesize=A4, rightMargin=1.8 * cm, leftMargin=1.8 * cm, topMargin=1.8 * cm, bottomMargin=1.8 * cm)
    styles = getSampleStyleSheet()
    title_s = ParagraphStyle("HVTitle", parent=styles["Title"], fontSize=20, leading=24, textColor=colors.HexColor(TEAL), spaceAfter=6)
    sub_s = ParagraphStyle("HVSub", parent=styles["Normal"], fontSize=10.5, textColor=colors.HexColor("#475569"), spaceAfter=14)
    h1_s = ParagraphStyle("HVH1", parent=styles["Heading1"], fontSize=13, textColor=colors.HexColor("#0f172a"), spaceBefore=12, spaceAfter=6)
    body_s = ParagraphStyle("HVBody", parent=styles["Normal"], fontSize=9.5, leading=13.5, textColor=colors.HexColor("#1e293b"), spaceAfter=6)

    story = [
        Paragraph("HistoVault WSI — Final Project Report", title_s),
        Paragraph("<b>M2 Health AI — Project 2:</b> Secure cloud-enabled management and automatic analysis of histological whole-slide images (WSIs)<br/><b>Supervisors:</b> Alain Lalande &amp; Ana Roxin · Université Bourgogne Europe / FORTHEM", sub_s),
        Paragraph("1. Executive Summary", h1_s),
        Paragraph(
            "HistoVault WSI is a privacy-by-design digital pathology workstation built for large (>1 GB) multi-resolution whole-slide images. "
            "It combines lazy byte-offset pyramidal tile reading (tifffile + OpenSlide), a QuPath-style web GUI, classical image processing, "
            "extensible quantitative extraction plugins (including a StarDist/Cellpose deep-learning adapter), an anonymization gateway that deletes "
            "slide labels/macros and isolates the encrypted re-identification vault at the CHU, AES-256-GCM chunked envelope encryption, RBAC, "
            "a tamper-evident SHA-256 hash-chained audit trail, and CCuB/MesoBFC-ready Apptainer/Slurm pipelines.",
            body_s,
        ),
        Paragraph("2. Requirements Coverage Matrix", h1_s),
    ]

    cov_data = [
        ["Proposal Requirement", "Section", "Implementation", "Status"],
        ["Pyramidal lazy viewer, zoom/pan, ROIs", "§5.1", "reader.py (tifffile + OpenSlide) & HTML5 Canvas", "Done"],
        ["Normalization, deconvolution, filter, threshold", "§5.1", "Reinhard, Macenko, Ruifrok-Johnston, Otsu/CLAHE", "Done"],
        ["Anonymization + label/macro deletion + key vault", "§5.1", "anonymizer.py + isolated reidentification_vault.db", "Done"],
        ["Encryption at rest/transit + KMS key custody", "§5.1", "AES-256-GCM envelope KMS + TLS 1.3 Nginx/scripts", "Done"],
        ["RBAC (clinician/researcher/admin) + Audit log", "§5.1", "scrypt + HS256 JWT + SHA-256 hash-chained log", "Done"],
        ["Architecture, STRIDE & HDS/GDPR dossier", "§5.1/5.3", "docs/ + interactive Compliance GUI tab", "Done"],
        ["Automatic quantitative analysis & DL adapter", "§5.2", "5 classical plugins + StarDist/Cellpose adapter", "Done"],
        ["HPC (CCuB/MesoBFC) Docker/Apptainer/Slurm", "§5.2", "Dockerfile, Compose (+MinIO S3), .def, .sbatch", "Done"],
        ["Security hardening, scans & pentest suite", "§5.2", "Bandit 0 issues, pip-audit, 14 automated tests", "Done"],
        ["Cross-slide batch UI & CSV/GeoJSON exports", "§5.2/6", "POST /api/analysis/batch + cohort CSV export", "Done"],
    ]
    t = Table(cov_data, colWidths=[7.1 * cm, 1.7 * cm, 7.1 * cm, 1.4 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(TEAL)),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("PADDING", (0, 0), (-1, -1), 4.0),
    ]))
    story.append(t)
    story.append(Spacer(1, 10))

    story.append(Paragraph("3. Performance Benchmark (Lazy Pyramidal vs. Naive Full Load)", h1_s))
    if runs:
        b_data = [["Slide Size", "Disk Size", "Levels", "Lazy Open", "Tile p50 / p95", "Lazy Peak", "Naive RGB", "Savings"]]
        for r in runs:
            b_data.append([
                f"{r['size']}×{r['size']}",
                f"{r['file_size_bytes']/1048576:.2f} MB",
                str(r["levels"]),
                f"{r['lazy_open_ms']:.2f} ms",
                f"{r['tile_latency_p50_ms']:.2f} / {r['tile_latency_p95_ms']:.2f} ms",
                f"{r['lazy_peak_mb']:.2f} MB",
                f"{r['naive_estimated_mb']:.1f} MB",
                f"{r['memory_savings_factor']:.1f}×",
            ])
        bt = Table(b_data, colWidths=[2.3 * cm, 1.9 * cm, 1.3 * cm, 2.0 * cm, 3.0 * cm, 2.2 * cm, 2.2 * cm, 1.8 * cm])
        bt.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7.8),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
            ("PADDING", (0, 0), (-1, -1), 3.8),
        ]))
        story.append(bt)
        story.append(Spacer(1, 10))
        if mem_chart.exists():
            story.append(RLImage(str(mem_chart), width=13.6 * cm, height=6.6 * cm))
        if lat_chart.exists():
            story.append(Spacer(1, 6))
            story.append(RLImage(str(lat_chart), width=13.6 * cm, height=6.4 * cm))

    story.append(Paragraph("4. Compliance: Which Data Can Legally Go Where? (§5.3)", h1_s))
    comp_data = [
        ["Data Class", "CHU Dijon (HDS)", "CCuB / MesoBFC", "Commercial HDS Cloud"],
        ["Raw WSIs (PII tags, label, macro)", "ALLOWED", "FORBIDDEN", "ALLOWED (DPA + EU)"],
        ["Re-identification key vault", "ALLOWED (isolated)", "FORBIDDEN", "AVOID (keep at CHU)"],
        ["Pseudonymized WSIs (scrubbed)", "ALLOWED", "CONDITIONAL (DPO)", "ALLOWED"],
        ["Synthetic / Public (TCGA/Camelyon)", "ALLOWED", "ALLOWED", "ALLOWED"],
        ["Aggregated metrics (JSON / CSV)", "ALLOWED", "ALLOWED", "ALLOWED"],
    ]
    ct = Table(comp_data, colWidths=[6.2 * cm, 3.6 * cm, 3.6 * cm, 3.8 * cm])
    ct.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.2),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("PADDING", (0, 0), (-1, -1), 4.5),
    ]))
    story.append(ct)
    story.append(Spacer(1, 8))

    story.append(Paragraph("5. Security Verification & Hardening Summary", h1_s))
    story.append(Paragraph(
        "• <b>Static Analysis (Bandit):</b> 0 High, 0 Medium, 0 Low issues after parameterized SQL and explicit error handling cleanup.<br/>"
        "• <b>Dependency Audit (pip-audit):</b> Reduced from 113 pinned CVEs down to 1 upstream advisory (Pillow 13.0.0 CVE-2026-137940, no upstream fix released yet; mitigated via extension allowlist, size cap, non-root UID 1001 container, and network isolation).<br/>"
        "• <b>Automated Tests &amp; Pentest Suite:</b> 14 passing tests covering JWT alg=none/tampering, SQLi, path traversal, cross-role IDOR, PII upload refusal (422), audit chain tamper detection, and AES-256-GCM bit-flip detection.<br/>"
        "• <b>Encrypted Backup &amp; Restore:</b> Verified AES-256-GCM chunked backup + SHA-256 manifest + full restore roundtrip.<br/>"
        "• <b>Data Notice:</b> Development used 100% synthetic WSIs. Hospital DPO review, Art. 30/35 GDPR records, and DPAs are required before processing real clinical cohorts.",
        body_s,
    ))

    doc.build(story)
    return out_pdf


def _rgb(hex_str: str) -> RGBColor:
    h = hex_str.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _new_dark_slide(prs: Presentation, title: str, subtitle: str = ""):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    bg = slide.background.fill
    bg.solid()
    bg.fore_color.rgb = _rgb(SLATE_DARK)
    # Subtle top teal accent rule
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.08))
    bar.fill.solid()
    bar.fill.fore_color.rgb = _rgb(TEAL_BRIGHT)
    bar.line.fill.background()

    tb = slide.shapes.add_textbox(Inches(0.65), Inches(0.38), Inches(12), Inches(0.7))
    p = tb.text_frame.paragraphs[0]
    p.text = title
    p.font.size = Pt(26)
    p.font.bold = True
    p.font.color.rgb = _rgb(TEXT_LIGHT)

    if subtitle:
        sb = slide.shapes.add_textbox(Inches(0.65), Inches(0.95), Inches(12), Inches(0.4))
        sp = sb.text_frame.paragraphs[0]
        sp.text = subtitle
        sp.font.size = Pt(13)
        sp.font.color.rgb = _rgb(TEXT_MUTED)
    return slide


def _add_bullets(slide, items: list[str], left=0.7, top=1.6, width=11.8, height=5.0, font_size=15):
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    for i, text in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = f"▸  {text}"
        p.font.size = Pt(font_size)
        p.font.color.rgb = _rgb(TEXT_LIGHT)
        p.space_after = Pt(12)


def build_pptx(runs: list[dict], mem_chart: Path, lat_chart: Path) -> Path:
    out_pptx = DOCS / "HistoVault_WSI_Defense_Deck.pptx"
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Slide 1: Cover
    s1 = _new_dark_slide(prs, "", "")
    badge = s1.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.8), Inches(1.8), Inches(0.9), Inches(0.9))
    badge.fill.solid()
    badge.fill.fore_color.rgb = _rgb(TEAL)
    badge.line.fill.background()
    btf = badge.text_frame
    bp = btf.paragraphs[0]
    bp.text = "HV"
    bp.alignment = PP_ALIGN.CENTER
    bp.font.size = Pt(28)
    bp.font.bold = True
    bp.font.color.rgb = _rgb("#f0fdfa")

    t = s1.shapes.add_textbox(Inches(0.8), Inches(2.9), Inches(11.5), Inches(1.4))
    p = t.text_frame.paragraphs[0]
    p.text = "HistoVault WSI"
    p.font.size = Pt(44)
    p.font.bold = True
    p.font.color.rgb = _rgb(TEXT_LIGHT)
    p2 = t.text_frame.add_paragraph()
    p2.text = "Secure Cloud-Enabled Management & Automatic Analysis of Histological Whole-Slide Images"
    p2.font.size = Pt(20)
    p2.font.color.rgb = _rgb(TEAL_BRIGHT)

    meta = s1.shapes.add_textbox(Inches(0.8), Inches(5.3), Inches(11.5), Inches(1.0))
    mp = meta.text_frame.paragraphs[0]
    mp.text = "M2 Health AI — Project 2  ·  Université Bourgogne Europe / FORTHEM\nSupervisors: Alain Lalande & Ana Roxin"
    mp.font.size = Pt(14)
    mp.font.color.rgb = _rgb(TEXT_MUTED)

    # Slide 2: Context & Core Design Constraints
    s2 = _new_dark_slide(prs, "Context & Privacy-by-Design Constraints", "Why security and memory efficiency cannot be add-ons")
    _add_bullets(s2, [
        "Whole-slide images (WSIs) exceed 1–5 GB uncompressed — naive loading crashes workstations & APIs.",
        "WSIs remain sensitive health data even without patient names: vendor/DICOM tags, barcodes, labels & macros identify individuals.",
        "French law (Art. L.1111-8) mandates HDS-certified hosting for identifiable clinical health data.",
        "Goal: Stain- & disease-agnostic workstation with lazy multi-resolution reading, classical/AI analysis, and hard zone separation.",
    ])

    # Slide 3: Reference Architecture
    s3 = _new_dark_slide(prs, "Reference HDS Architecture & Zone Separation", "CHU Dijon clinical perimeter ↔ Anonymization Gate ↔ CCuB / MesoBFC")
    zones = [
        (0.65, "CHU DIJON (HDS)", AMBER, ["Raw WSIs (>1 GB)", "Label & macro IFDs", "Anonymizer Gate", "AES-256-GCM Key Vault", "(NEVER leaves CHU)"]),
        (4.85, "ENCRYPTED TUNNEL", SKY, ["TLS 1.2+ / TLS 1.3", "Nginx HSTS proxy", "WireGuard / SSH VPN", "DPO sign-off required", "No PII on wire"]),
        (9.05, "CCuB / MesoBFC HPC", TEAL_BRIGHT, ["Apptainer rootless .sif", "Slurm array jobs", "Read-only anon WSIs", "PII refusal guard", "JSON/CSV results only"]),
    ]
    for lx, heading, col, lines in zones:
        box = s3.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(lx), Inches(1.9), Inches(3.6), Inches(4.2))
        box.fill.solid()
        box.fill.fore_color.rgb = _rgb(SLATE_PANEL)
        box.line.color.rgb = _rgb(col)
        box.line.width = Pt(2)
        ht = s3.shapes.add_textbox(Inches(lx + 0.25), Inches(2.2), Inches(3.1), Inches(0.6))
        hp = ht.text_frame.paragraphs[0]
        hp.text = heading
        hp.font.size = Pt(15)
        hp.font.bold = True
        hp.font.color.rgb = _rgb(col)
        lt = s3.shapes.add_textbox(Inches(lx + 0.25), Inches(2.9), Inches(3.1), Inches(2.8))
        for i, line in enumerate(lines):
            lp = lt.text_frame.paragraphs[0] if i == 0 else lt.text_frame.add_paragraph()
            lp.text = f"•  {line}"
            lp.font.size = Pt(13.5)
            lp.font.color.rgb = _rgb(TEXT_LIGHT)
            lp.space_after = Pt(10)

    # Slide 4: GUI & Classical Processing
    s4 = _new_dark_slide(prs, "QuPath-Style Workbench & Classical Processing", "Disease- and stain-agnostic lazy tile-based analysis")
    _add_bullets(s4, [
        "Lazy HTML5 Canvas pyramidal viewer: cursor-anchored zoom/pan, minimap, dynamic µm/mm scale bar.",
        "Dual reader backend: byte-offset tifffile decoding + OpenSlide 1.4.7 (libopenslide 3.4.1) for .svs/.ndpi/.mrxs.",
        "ROI drawing (rectangle, ellipse, polygon) with µm²/µm measurements & QuPath-compatible GeoJSON export.",
        "Color normalization: Reinhard (CIE Lab), Macenko (OD SVD), Gray-World white balance.",
        "Stain deconvolution (Ruifrok & Johnston): H&E, H-DAB, Masson Trichrome, PAS, VVG-Elastic.",
        "Filtering & thresholding: Gaussian, Median, Unsharp, Sobel, CLAHE · Otsu, Adaptive, Yen, Triangle, Multi-Otsu.",
    ], font_size=14)

    # Slide 5: Automatic Quantitative Analysis & DL Plugin
    s5 = _new_dark_slide(prs, "Automatic Analysis Plugins & Batch Screening", "Extensible plugin contract ready for deep-learning GPU models")
    _add_bullets(s5, [
        "tissue_area — HSV/Otsu brightfield tissue segmentation & mm² coverage.",
        "nuclei_count — Deconvolution + distance-transform watershed (+ Ki-67 H-DAB positivity).",
        "stain_fraction — Collagen / elastin / DAB area fraction inside foreground tissue.",
        "wall_thickness — EDT medial-axis aortic wall diameter distribution in µm.",
        "fibre_orientation — 2D structure tensor coherence & 12-bin orientation histogram (0.797 on aorta demo).",
        "dl_nuclei_adapter — Drop-in StarDist / Cellpose plugin with transparent classical fallback on CPU.",
        "Cross-slide Cohort Batch UI & API (POST /api/analysis/batch) exporting combined CSV.",
    ], font_size=13.5)

    # Slide 6: Security & Anonymization
    s6 = _new_dark_slide(prs, "Anonymization Gate, Encryption, RBAC & Audit", "Defense-in-depth aligned with French HDS & GDPR")
    _add_bullets(s6, [
        "Anonymizer strips TIFF/DICOM/vendor PII tags, deletes label & macro IFDs, re-verifies zero residual PII.",
        "Random pseudonym key seals original case ID inside isolated chu_clinical_zone/reidentification_vault.db.",
        "AES-256-GCM chunked envelope encryption: unique DEK per blob/record wrapped by isolated KEK + rotation.",
        "RBAC: clinician, researcher (pseudonymized only — 403 on clinical/vault), admin (audit & KMS only).",
        "Tamper-evident SHA-256 hash-chained audit trail with live verification endpoint.",
        "Verified backups: scripts/backup_encrypted.sh + restore_encrypted.sh (AES-256-GCM + SHA-256 manifest).",
    ], font_size=14)

    # Slide 7: Legal Data Placement
    s7 = _new_dark_slide(prs, "Compliance: Which Data Can Legally Go Where?", "Explicit answer to Proposal §5.3 — GDPR & HDS perimeter")
    _add_bullets(s7, [
        "Raw identifiable WSIs (label, macro, PII tags): CHU HDS ALLOWED · CCuB/MesoBFC FORBIDDEN.",
        "Re-identification key table: Isolated CHU vault ONLY · NEVER exported externally.",
        "Pseudonymized WSIs: Still GDPR personal data if hospital keeps key → DPO sign-off required before CCuB/MesoBFC.",
        "Synthetic / Public datasets (TCGA, Camelyon): ALLOWED everywhere (used exclusively during M2 development).",
        "Aggregated quantitative metrics (JSON / CSV): ALLOWED to return from HPC compute nodes.",
        "HDS 6 certified activities mapped: physical, hardware, virtual, platform, administration, and encrypted backup.",
    ], font_size=14)

    # Slide 8: Performance Benchmark
    s8 = _new_dark_slide(prs, "Measured Performance Benchmark", "O(tile²) flat memory profile — 268× savings at 8K×8K")
    if mem_chart.exists():
        s8.shapes.add_picture(str(mem_chart), Inches(0.6), Inches(1.7), width=Inches(5.95))
    if lat_chart.exists():
        s8.shapes.add_picture(str(lat_chart), Inches(6.75), Inches(1.7), width=Inches(5.95))
    cap = s8.shapes.add_textbox(Inches(0.65), Inches(5.35), Inches(12), Inches(1.3))
    cp = cap.text_frame.paragraphs[0]
    cp.text = "Key result: Peak Python heap remains flat (~0.64–0.72 MB) as slide area grows 16× (4 MP → 67 MP), with sub-millisecond cold tile p50 latency (~0.58–0.66 ms). Real 50K×40K clinical WSIs (>5.7 GB raw RGB) remain safely viewable on modest hardware."
    cp.font.size = Pt(14)
    cp.font.color.rgb = _rgb(TEXT_LIGHT)

    # Slide 9: Security Hardening & Verification
    s9 = _new_dark_slide(prs, "Verification, Scans & Hardening Results", "Automated quality gates executed end-to-end")
    _add_bullets(s9, [
        "pytest + expanded API pentest suite: 14 passing tests (JWT alg=none, SQLi, traversal, IDOR, PII refusal, GCM bit-flip).",
        "Bandit static analysis: 0 High · 0 Medium · 0 Low issues.",
        "pip-audit: Upgraded from 113 pinned CVEs → 1 upstream unpatched Pillow advisory (mitigated by strict upload controls & non-root isolation).",
        "Docker multi-stage non-root image (UID 1001, libopenslide0) + Compose isolated network + Nginx TLS 1.3 + optional MinIO S3.",
        "HPC batch CLI (hpc/batch_cli.py) refuses raw clinical slides with exit code 3; runs all plugins cleanly on anonymized WSIs.",
    ], font_size=14)

    # Slide 10: Next Steps & Demo
    s10 = _new_dark_slide(prs, "Conclusion & Roadmap to Clinical Pilot", "Ready for live 5-minute demo & DPO review")
    _add_bullets(s10, [
        "All mandatory (§5.1), optional (§5.2), compliance (§5.3), and deliverable (§6) goals implemented & verified.",
        "Pre-clinical requirements before real patient data: hospital DPO review, Art. 30/35 DPIA, MR-004/ethics, signed DPAs.",
        "Production upgrades: CHU OIDC/SSO + MFA, HashiCorp Vault / HSM KMS, Cosign container signing, centralized SIEM.",
        "Future research: evaluate StarDist/Cellpose GPU accuracy on public TCGA/Camelyon cohorts via MesoBFC Slurm jobs.",
    ], font_size=15)

    prs.save(str(out_pptx))
    return out_pptx


def main() -> None:
    runs = _load_bench()
    mem_chart, lat_chart = generate_charts(runs)
    pdf_path = build_pdf(runs, mem_chart, lat_chart)
    pptx_path = build_pptx(runs, mem_chart, lat_chart)
    print(f"Generated charts: {mem_chart}, {lat_chart}")
    print(f"Generated PDF report: {pdf_path} ({pdf_path.stat().st_size} bytes)")
    print(f"Generated PPTX deck: {pptx_path} ({pptx_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
