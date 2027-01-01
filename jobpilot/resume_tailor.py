"""A resume copy per job: same facts as data/resume_data.yaml, reordered so the most relevant come first.

Nothing is added or reworded except the headline (picked from the `headlines` list in the
data file) and the summary's opening clause, which only names skills already in the resume.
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


def _headline(data: dict, title: str) -> str:
    """First matching entry of the resume's own `headlines` (title regex -> headline)."""
    for pat, head in (data.get("headlines") or {}).items():
        if re.search(pat, title, re.I):
            return head
    return data["headline"]


_AI_TITLE = re.compile(r"\bai\b|automation|generative|gen.?ai|comfyui|n8n|prompt|\bllm|creative technolog|\bpipeline", re.I)
_AI_TERMS = re.compile(r"comfyui|n8n|zapier|generative ai|stable diffusion|ai[- ](?:video|image|tools?|agents?|workflows?|automation)|\bllms?\b", re.I)


def is_ai_job(job: Job) -> bool:
    return bool(_AI_TITLE.search(job.title)) or len(set(m.lower() for m in _AI_TERMS.findall(job.description or ""))) >= 2


def ai_lines(data: dict) -> str:
    """The AI items as resume text, for matching and cover notes."""
    return "\n".join(["AI PROJECTS"] + [f"• {x}" for x in data.get("ai_projects") or []]
                     + ["AI SKILLS"] + list(data.get("ai_skills") or []))


def tailor(data: dict, job: Job) -> dict:
    jd = f"{job.title} {job.title} {job.description}".lower()
    jw = _words(jd)
    d = dict(data)
    d["headline"] = _headline(data, job.title)
    pin = (data.get("pinned") or "\0").lower()   # the line you always want first, whatever the job says
    d["experience"] = [dict(e, bullets=sorted(e["bullets"], key=lambda b: (pin not in b.lower(), -_rel(b, jw, jd)))) for e in data["experience"]]
    d["projects"] = sorted(data["projects"], key=lambda p: -_rel(p, jw, jd))
    d["skills"] = sorted(data["skills"], key=lambda s: -_rel(s, jw, jd))
    focus = [t for t in ["Unreal Engine", "Blender", "Houdini", "Nuke", "After Effects", "MetaHuman", "motion capture",
                         "product visualisation", "motion graphics", "lighting", "look development", "compositing"]
             if not (is_ai_job(job) and data.get("ai_summary")) and t.lower() in jd and t.lower() in yaml.safe_dump(data).lower()][:4]
    if focus:
        d["summary"] = data["summary"].replace(
            "3D generalist and Unreal Engine artist",
            f"3D generalist and Unreal Engine artist ({', '.join(focus)})", 1)
    if data.get("ai_projects") and is_ai_job(job):  # AI work first, then the two most relevant 3D projects
        d["summary"] = f"{data['summary'].strip()} {data.get('ai_summary', '')}".strip()
        d["projects"] = sorted(data["ai_projects"], key=lambda p: -_rel(p, jw, jd)) + d["projects"][:2]
        d["experience"] = [dict(e, bullets=e["bullets"][:3]) for e in d["experience"]]  # keep it to one page
        mine = list(data.get("ai_skills") or [])
        d["skills"] = mine + [s for s in d["skills"] if s.partition(":")[0] not in {m.partition(":")[0] for m in mine}]
    return d


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render(d: dict, out: Path, size: float = 9.3) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    base = dict(fontName="Helvetica", fontSize=size, leading=size * 1.31, alignment=TA_LEFT)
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
                  colWidths=[136 * mm, 37.7 * mm], hAlign="LEFT")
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
    if doc.page > 1 and size > 8.6:  # a line or two over: shrink slightly rather than spill onto page 2
        return render(d, out, size - 0.2)
    return out


def resume_for(job: Job, data_path: Path, out_dir: Path) -> Path | None:
    if not data_path.exists():
        return None
    d = tailor(load(data_path), job)
    who = "" if job.company.strip().lower() == job.title.strip().lower() else job.company   # some posts repeat the title as the company
    safe = re.sub(r"[^A-Za-z0-9]+", "_", f"{d['name']}_Resume_{who}")[:80].strip("_")
    return render(d, out_dir / job.id / f"{safe}.pdf")
