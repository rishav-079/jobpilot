"""A resume copy per job: same facts as data/resume_data.yaml, reordered so the most relevant come first.

Nothing is added or reworded except the summary's opening clause, which only names
skills that already appear in the resume.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from jobpilot.models import Job
from jobpilot.tailor import _words

_SKILL_TERMS = ["unreal engine", "blender", "houdini", "nuke", "after effects", "metahuman", "motion capture", "rokoko",
                "substance", "3dequalizer", "match-move", "compositing", "lighting", "look development", "lookdev",
                "product visualisation", "product visualization", "archviz", "motion graphics", "motion design",
                "animation", "rigging", "modelling", "modeling", "texturing", "simulation", "vfx", "cgi", "real-time",
                "sequencer", "cinematic", "geometry nodes", "photoshop", "broadcast", "billboard", "environment"]


def _rel(text: str, jd_words: set[str], jd: str) -> float:
    score = len(_words(text) & jd_words)
    score += 3 * sum(1 for t in _SKILL_TERMS if t in text.lower() and t in jd)
    return score


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def tailor(data: dict, job: Job) -> dict:
    jd = f"{job.title} {job.title} {job.description}".lower()
    jw = _words(jd)
    d = dict(data)
    d["experience"] = [dict(e, bullets=sorted(e["bullets"], key=lambda b: -_rel(b, jw, jd))) for e in data["experience"]]
    d["projects"] = sorted(data["projects"], key=lambda p: -_rel(p, jw, jd))
    d["skills"] = sorted(data["skills"], key=lambda s: -_rel(s, jw, jd))
    focus = [t for t in ["Unreal Engine", "Blender", "Houdini", "Nuke", "After Effects", "MetaHuman", "motion capture",
                         "product visualisation", "motion graphics", "lighting", "look development", "compositing"]
             if t.lower() in jd and t.lower() in yaml.safe_dump(data).lower()][:4]
    if focus:
        d["summary"] = data["summary"].replace(
            "3D generalist and Unreal Engine artist",
            f"3D generalist and Unreal Engine artist ({', '.join(focus)})", 1)
    return d


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render(d: dict, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    base = dict(fontName="Helvetica", fontSize=9.3, leading=12.2, alignment=TA_LEFT)
    st = {
        "name": ParagraphStyle("n", fontName="Helvetica-Bold", fontSize=18, leading=21),
        "head": ParagraphStyle("h", fontName="Helvetica", fontSize=10.5, leading=13, textColor="#444444"),
        "meta": ParagraphStyle("m", **{**base, "fontSize": 8.8, "textColor": "#333333"}),
        "sec": ParagraphStyle("s", fontName="Helvetica-Bold", fontSize=10, leading=13, spaceBefore=7, spaceAfter=2),
        "role": ParagraphStyle("r", **{**base, "fontName": "Helvetica-Bold"}),
        "body": ParagraphStyle("b", **base),
        "bul": ParagraphStyle("u", **{**base, "leftIndent": 9, "bulletIndent": 0}),
    }
    f = []
    f += [Paragraph(_esc(d["name"]), st["name"]), Paragraph(_esc(d["headline"]), st["head"]), Spacer(1, 2),
          Paragraph(_esc(d["contact"]), st["meta"]), Paragraph(_esc(d["links"]), st["meta"])]
    f += [Paragraph("SUMMARY", st["sec"]), Paragraph(_esc(d["summary"]), st["body"])]
    f.append(Paragraph("EXPERIENCE", st["sec"]))
    for e in d["experience"]:
        t = Table([[Paragraph(_esc(e["role"]), st["role"]), Paragraph(_esc(e["dates"]), st["meta"])]],
                  colWidths=[140 * mm, 38 * mm])
        t.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                               ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                               ("ALIGN", (1, 0), (1, 0), "RIGHT")]))
        f.append(t)
        f += [Paragraph(_esc(b), st["bul"], bulletText="•") for b in e["bullets"]]
    f.append(Paragraph("PROJECTS", st["sec"]))
    for p in d["projects"]:
        head, _, rest = p.partition(". ")
        f.append(Paragraph(f"<b>{_esc(head)}.</b> {_esc(rest)}", st["bul"], bulletText="•"))
    f.append(Paragraph("SKILLS", st["sec"]))
    for s in d["skills"]:
        head, _, rest = s.partition(": ")
        f.append(Paragraph(f"<b>{_esc(head)}:</b> {_esc(rest)}", st["body"]))
    f.append(Paragraph("EDUCATION", st["sec"]))
    f += [Paragraph(_esc(x), st["body"]) for x in d["education"]]
    f.append(Paragraph(f"Languages: {_esc(d['languages'])}", st["body"]))
    doc = SimpleDocTemplate(str(out), pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=13 * mm,
                            bottomMargin=12 * mm, title=f"{d['name']} — Resume", author=d["name"])
    doc.build(f)
    return out


def resume_for(job: Job, data_path: Path, out_dir: Path) -> Path | None:
    if not data_path.exists():
        return None
    d = tailor(load(data_path), job)
    safe = re.sub(r"[^A-Za-z0-9]+", "_", f"{d['name']}_Resume_{job.company}")[:80].strip("_")
    return render(d, out_dir / job.id / f"{safe}.pdf")
