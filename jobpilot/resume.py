from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from pypdf import PdfReader

# A broad vocabulary; anything in search.skills from config is added on top.
SKILL_VOCAB = [s.strip() for s in """
python, java, javascript, typescript, go, golang, rust, c++, c#, ruby, php, kotlin, swift, scala, sql, nosql, bash,
react, next.js, nextjs, vue, angular, svelte, node.js, nodejs, express, django, flask, fastapi, spring, rails, laravel,
html, css, tailwind, redux, graphql, rest api, grpc, websockets,
aws, gcp, azure, docker, kubernetes, terraform, ansible, ci/cd, jenkins, github actions, linux, nginx, serverless,
postgres, postgresql, mysql, mongodb, redis, elasticsearch, kafka, rabbitmq, spark, hadoop, airflow, dbt, snowflake, bigquery,
pandas, numpy, scikit-learn, pytorch, tensorflow, keras, machine learning, deep learning, nlp, llm, computer vision, opencv,
data analysis, data science, data engineering, etl, tableau, power bi, excel, statistics,
figma, sketch, photoshop, illustrator, after effects, premiere, ui, ux, product design, prototyping,
blender, maya, houdini, nuke, unreal engine, unity, cinema 4d, 3d animation, vfx, compositing, motion graphics,
n8n, zapier, ai agents, workflow automation, playwright, generative ai, stable diffusion, comfyui, video editing, davinci resolve, storyboarding,
android, ios, flutter, react native, selenium, cypress, jest, pytest, qa,
agile, scrum, jira, product management, seo, content writing, marketing, sales
""".replace("\n", " ").split(",") if s.strip()]


def _vocab(extra: list[str] | None = None) -> list[str]:
    return sorted(set(SKILL_VOCAB + [e.lower() for e in (extra or [])]))


@lru_cache(maxsize=4)
def resume_text(pdf_path: str) -> str:
    p = Path(pdf_path)
    if not p.exists():
        return ""
    if p.suffix.lower() in (".txt", ".md"):
        return p.read_text()
    reader = PdfReader(str(p))
    text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
    return re.sub(r"[ \t]+", " ", text).strip()


def find_skills(text: str, extra: list[str] | None = None) -> set[str]:
    t = text.lower()
    found = set()
    for s in _vocab(extra):
        if re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", t):
            found.add(s)
    return found
