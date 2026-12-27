import json
from pathlib import Path

from pdf_to_markdown import PositionalReference


def load_chunks(path: Path) -> list[dict]:
    raw: list[dict] = json.loads(path.read_text())
    result = []
    for i, item in enumerate(raw):
        meta = item.get('metadata', {})
        heading_chain = ' / '.join(
            meta[key] for key in ('h2', 'h3', 'h4', 'h5') if meta.get(key)
        )
        result.append({
            'array_index': i,
            'page_content': item.get('page_content', ''),
            'chapter': heading_chain or None,
            # The positional reference that the splitters read in the markdown
            'reference': meta.get('reference'),
            'page': meta.get('page'),
        })
    return result


def get_chapters(chunks: list[dict]) -> list[str]:
    seen: list[str] = []
    for chunk in chunks:
        chapter = chunk.get('chapter')
        if chapter and chapter not in seen:
            seen.append(chapter)
    return seen


def find_chunks_by_reference(chunks: list[dict], reference: PositionalReference) -> list[dict]:
    """The chunks of the element that the reference names and of everything it
    holds (a sub-chapter selects its paragraphs and sentences): a chunk whose
    reference is this one, or one that this one is the ancestor of."""
    found = []
    for chunk in chunks:
        try:
            chunk_reference = PositionalReference.parse(chunk.get('reference') or '')
        except ValueError:
            continue
        if chunk_reference == reference or reference.is_ancestor_of(chunk_reference):
            found.append(chunk)
    return found
