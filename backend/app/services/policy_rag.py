"""
PostgreSQL-backed Leave Policy Library & RAG Retrieval Service.
Supports Markdown/Text and PDF uploads, version activation, and active-only search.
"""
import io
import re
from datetime import date
from typing import Any, Dict, List, Optional
from sqlalchemy.orm import Session

from app.leave_assistant_models import HRLeavePolicyChunk, HRLeavePolicyDocument


def extract_text_from_pdf(pdf_bytes: bytes) -> str:
    """Extract readable text from an uploaded PDF file."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages.append(f"## Page {idx}\n{txt}")
    return "\n\n".join(pages)


def chunk_policy_text(raw_text: str, max_chars: int = 1200) -> List[Dict[str, str]]:
    """Split policy document into section-tagged chunks preserving headings."""
    lines = raw_text.splitlines()
    sections: List[Dict[str, str]] = []
    cur_section_ref = "General"
    cur_heading = "Overview"
    cur_buf: List[str] = []

    heading_re = re.compile(r"^(#{1,4})\s+(.+)$")
    num_re = re.compile(r"^((?:\d+\.)+\d*|\bSection\s+\d+(?:\.\d+)*)[:\.\s-]+(.+)$", re.IGNORECASE)

    def flush():
        text = "\n".join(cur_buf).strip()
        if not text:
            return
        # Sub-split oversized sections cleanly by paragraph
        if len(text) <= max_chars:
            sections.append({
                "section_ref": cur_section_ref[:100],
                "heading": cur_heading[:255],
                "content": text,
            })
        else:
            part = ""
            part_idx = 1
            for para in text.split("\n\n"):
                if len(part) + len(para) + 2 > max_chars and part:
                    sections.append({
                        "section_ref": f"{cur_section_ref} (Part {part_idx})"[:100],
                        "heading": cur_heading[:255],
                        "content": part.strip(),
                    })
                    part = para
                    part_idx += 1
                else:
                    part = f"{part}\n\n{para}" if part else para
            if part.strip():
                sections.append({
                    "section_ref": (
                        f"{cur_section_ref} (Part {part_idx})" if part_idx > 1 else cur_section_ref
                    )[:100],
                    "heading": cur_heading[:255],
                    "content": part.strip(),
                })

    for line in lines:
        stripped = line.strip()
        m_md = heading_re.match(stripped)
        m_num = num_re.match(stripped) if not m_md else None
        if m_md:
            flush()
            cur_buf = []
            title = m_md.group(2).strip()
            cur_heading = title
            cur_section_ref = title[:80]
        elif m_num:
            flush()
            cur_buf = []
            sec_num = m_num.group(1).strip()
            title = m_num.group(2).strip()
            cur_section_ref = sec_num
            cur_heading = title
        else:
            cur_buf.append(line)

    flush()
    if not sections and raw_text.strip():
        sections.append({
            "section_ref": "General",
            "heading": "Policy",
            "content": raw_text.strip()[:max_chars],
        })
    return sections


def ingest_policy(
    db: Session,
    title: str,
    version: str,
    effective_date: date,
    raw_content: str,
    source_filename: Optional[str] = None,
    created_by_user_id: Optional[int] = None,
    activate: bool = True,
) -> HRLeavePolicyDocument:
    """Create a versioned policy document and its searchable chunks."""
    if activate:
        db.query(HRLeavePolicyDocument).update({"is_active": False})

    doc = HRLeavePolicyDocument(
        title=title.strip(),
        version=version.strip(),
        effective_date=effective_date,
        is_active=activate,
        source_filename=source_filename,
        raw_content=raw_content,
        created_by_user_id=created_by_user_id,
    )
    db.add(doc)
    db.flush()

    chunks = chunk_policy_text(raw_content)
    for idx, ch in enumerate(chunks):
        db.add(
            HRLeavePolicyChunk(
                policy_id=doc.id,
                section_ref=ch["section_ref"],
                heading=ch["heading"],
                content=ch["content"],
                chunk_index=idx,
            )
        )
    db.commit()
    db.refresh(doc)
    return doc


def activate_policy(db: Session, policy_id: int) -> Optional[HRLeavePolicyDocument]:
    """Mark a specific policy version active and deactivate all others."""
    doc = db.query(HRLeavePolicyDocument).filter(HRLeavePolicyDocument.id == policy_id).first()
    if not doc:
        return None
    db.query(HRLeavePolicyDocument).update({"is_active": False})
    doc.is_active = True
    db.commit()
    db.refresh(doc)
    return doc


def search_active_policy(db: Session, query: str, top_k: int = 5) -> Dict[str, Any]:
    """
    Search chunks belonging to the currently active HRLeavePolicyDocument.
    Uses keyword/token overlap scoring so it works uniformly on PostgreSQL and SQLite.
    """
    active_doc = (
        db.query(HRLeavePolicyDocument)
        .filter(HRLeavePolicyDocument.is_active == True)
        .order_by(HRLeavePolicyDocument.effective_date.desc(), HRLeavePolicyDocument.id.desc())
        .first()
    )
    if not active_doc:
        return {"has_active_policy": False, "policy": None, "passages": []}

    chunks = (
        db.query(HRLeavePolicyChunk)
        .filter(HRLeavePolicyChunk.policy_id == active_doc.id)
        .order_by(HRLeavePolicyChunk.chunk_index)
        .all()
    )

    tokens = [t for t in re.findall(r"[a-z0-9]{2,}", (query or "").lower())]
    scored = []
    for ch in chunks:
        haystack = f"{ch.section_ref} {ch.heading} {ch.content}".lower()
        score = sum(haystack.count(tok) for tok in tokens) if tokens else 1
        # Boost heading matches
        heading_low = f"{ch.section_ref} {ch.heading}".lower()
        score += sum(3 for tok in tokens if tok in heading_low)
        scored.append((score, ch))

    scored.sort(key=lambda item: (-item[0], item[1].chunk_index))
    top_chunks = [ch for s, ch in scored if s > 0][:top_k]
    if not top_chunks and chunks:
        top_chunks = chunks[: min(2, top_k)]

    return {
        "has_active_policy": True,
        "policy": {
            "id": active_doc.id,
            "title": active_doc.title,
            "version": active_doc.version,
            "effective_date": str(active_doc.effective_date),
        },
        "passages": [
            {
                "section_ref": ch.section_ref,
                "heading": ch.heading,
                "content": ch.content,
            }
            for ch in top_chunks
        ],
    }
