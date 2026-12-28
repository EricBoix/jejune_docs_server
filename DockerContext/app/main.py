import os
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import yaml
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pdf_to_markdown import PositionalReference

from .catalog import CatalogService
from .chunks import find_chunks_by_reference, get_chapters, load_chunks
from .position_table import PositionTable, PositionTableError


class ServerSettings:
    def __init__(self) -> None:
        self.dev_mode: bool = os.environ.get('DEV_MODE', 'false').lower() == 'true'
        self.include_pdfs: bool = os.environ.get('INCLUDE_PDFS', 'false').lower() == 'true'
        self.docs_base: Path = Path(
            os.environ.get('DEV_DOCS_MOUNT', '/docs-mount') if self.dev_mode else '/docs'
        )


_PROJECT_LINK_YAML = (
    "https://raw.githubusercontent.com/EricBoix/jejune_project/main/GitHostingSite.yaml"
)


class ProjectLinkCache:
    def __init__(self) -> None:
        self._link: str | None = None

    def get(self) -> str:
        if self._link is None:
            self._link = self._fetch()
        return self._link

    def _fetch(self) -> str:
        try:
            with urllib.request.urlopen(_PROJECT_LINK_YAML, timeout=5) as resp:
                data = yaml.safe_load(resp.read().decode())
            site = data.get("git_hosting_site") or ""
            repo = data.get("project_repository_name") or ""
            return site + repo
        except Exception:
            return ""


@asynccontextmanager
async def lifespan(application: FastAPI):
    application.state.settings = ServerSettings()
    application.state.catalog_service = CatalogService()
    application.state.project_link_cache = ProjectLinkCache()
    # The position table of each document, with the hashes of the two files it
    # was derived from (a replaced file derives it again)
    application.state.position_tables = {}
    yield


app = FastAPI(
    title="jejune_docs_server",
    description=(
        "HTTP service for jejune_doc repositories. "
        "Provides catalog search and per-document access to markdown, PDF, and graph extractions.\n\n"
        "Internal endpoints (`/config`, `/project-link`) serve the landing page only "
        "and are excluded from this schema."
    ),
    version="0.1.0",
    docs_url="/swagger",
    lifespan=lifespan,
)

app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"])

# (/app/static in the container: the directory of this module)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


@app.get("/", include_in_schema=False)
async def landing():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/config", include_in_schema=False)
def get_config():
    return {
        "kg_graph_viewer_url": os.environ.get("KG_GRAPH_VIEWER_URL", ""),
        "markdown_browser_url": os.environ.get("MARKDOWN_BROWSER_URL", ""),
        "markdown_browser_trigger_url": os.environ.get("MARKDOWN_BROWSER_TRIGGER_URL", ""),
    }


@app.get("/project-link", include_in_schema=False)
def get_project_link(request: Request):
    return {"link": request.app.state.project_link_cache.get()}


def _doc_path(doc: dict, field: str, settings: ServerSettings) -> Path | None:
    rel = doc.get(field)
    if not rel:
        return None
    path = settings.docs_base / doc['name'] / rel
    return path if path.exists() else None


def _find_graph_extraction(doc: dict, model_name: str, chunk_short_name: str) -> dict | None:
    for entry in (doc.get('graph_extractions') or []):
        if entry.get('model_name') == model_name and entry.get('chunk_short_name') == chunk_short_name:
            return entry
    return None


def _require_graph_extraction(doc: dict, model_name: str, chunk_short_name: str) -> dict:
    entry = _find_graph_extraction(doc, model_name, chunk_short_name)
    if entry is None:
        raise HTTPException(
            404, f"No graph extraction found for model='{model_name}' chunk='{chunk_short_name}'"
        )
    return entry


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------

@app.get('/catalog', summary='List all catalog entries with metadata')
def list_catalog(request: Request):
    return request.app.state.catalog_service.get_catalog()


@app.get('/catalog/search', summary='Search catalog by query string (case-insensitive substring)')
def search(q: str, request: Request):
    return request.app.state.catalog_service.search_catalog(q)


# ---------------------------------------------------------------------------
# Document content
# ---------------------------------------------------------------------------

# The path of the markdown of each profile (see OutputProfile): the clean one is
# the one for display, and the one that /markdown-url gives by default
MARKDOWN_PROFILE_PATHS = {'clean': 'markdown', 'annotated': 'markdown/annotated'}

@app.get('/docs/{name}/markdown/clean', summary='Same as /markdown: the markdown for display')
@app.get('/docs/{name}/markdown', summary='Raw markdown content, without the comments of the converter when the document has a clean file')
def get_markdown(name: str, request: Request):
    doc = _require_doc(name, request)
    settings = request.app.state.settings
    # The clean file is the one for display (the browser); a document without it
    # serves its markdown_file, as before
    path = _doc_path(doc, 'clean_markdown_file', settings) or _doc_path(doc, 'markdown_file', settings)
    if not path:
        raise HTTPException(404, 'No markdown file available for this document')
    return FileResponse(path, media_type='text/markdown; charset=utf-8')


@app.get('/docs/{name}/markdown/annotated', summary='Raw markdown content with every comment of the converter (page markers, references of the sentences)')
def get_markdown_annotated(name: str, request: Request):
    doc = _require_doc(name, request)
    path = _doc_path(doc, 'markdown_file', request.app.state.settings)
    if not path:
        raise HTTPException(404, 'No markdown file available for this document')
    return FileResponse(path, media_type='text/markdown; charset=utf-8')


def _position_table(doc: dict, request: Request) -> PositionTable:
    settings = request.app.state.settings
    annotated_path = _doc_path(doc, 'markdown_file', settings)
    clean_path = _doc_path(doc, 'clean_markdown_file', settings)
    if not annotated_path or not clean_path:
        raise HTTPException(404, 'This document has no annotated and clean markdown: no position table')
    annotated = annotated_path.read_bytes().decode('utf-8')
    clean = clean_path.read_bytes().decode('utf-8')
    hashes = (PositionTable.hash_of(annotated), PositionTable.hash_of(clean))
    cached = request.app.state.position_tables.get(doc['name'])
    if cached and cached[0] == hashes:
        return cached[1]
    try:
        table = PositionTable.derive(annotated, clean)
    except PositionTableError as error:
        raise HTTPException(409, str(error))
    request.app.state.position_tables[doc['name']] = (hashes, table)
    return table


@app.get('/docs/{name}/references/{reference}/range', summary='Range of a positional reference in the clean markdown')
def get_reference_range(name: str, reference: str, request: Request):
    doc = _require_doc(name, request)
    try:
        parsed = PositionalReference.parse(reference)
    except ValueError:
        raise HTTPException(400, f"'{reference}' is not the text of a positional reference")
    table = _position_table(doc, request)
    found = table.range_of(parsed)
    if found is None:
        raise HTTPException(404, f"No element of this document has the reference '{reference}'")
    return {'reference': parsed.text, **found.as_dict(), 'markdown_hash': table.markdown_hash}


def _parsed_reference(reference: str) -> PositionalReference:
    try:
        return PositionalReference.parse(reference)
    except ValueError:
        raise HTTPException(400, f"'{reference}' is not the text of a positional reference")


@app.get('/docs/{name}/references/{reference}', summary='The element that a positional reference names')
def get_reference(name: str, reference: str, request: Request):
    doc = _require_doc(name, request)
    parsed = _parsed_reference(reference)
    table = _position_table(doc, request)
    found = table.range_of(parsed)
    if found is None:
        raise HTTPException(404, f"No element of this document has the reference '{reference}'")
    parent = parsed.parent()
    return {
        'reference': parsed.text,
        'kind': found.kind.value,
        'parent': parent.text if parent is not None else None,
        'text': table.text_of(parsed),
        **found.provenance(),
    }


@app.post('/docs/{name}/references/ranges', summary='Ranges of several positional references in one call')
def get_reference_ranges(name: str, request: Request, references: list[str] = Body(...)):
    doc = _require_doc(name, request)
    table = _position_table(doc, request)
    ranges = {}
    for reference in references:
        found = table.range_of(_parsed_reference(reference))
        # A reference that does not resolve is told, never defaulted
        ranges[reference] = None if found is None else found.as_dict()
    return {'markdown_hash': table.markdown_hash, 'ranges': ranges}


@app.get('/docs/{name}/position-table', summary='Whole position table of a document (for debugging and tests)')
def get_position_table(name: str, request: Request):
    doc = _require_doc(name, request)
    table = _position_table(doc, request)
    return {
        'markdown_hash': table.markdown_hash,
        'ranges': {reference: found.as_dict() for reference, found in table.ranges.items()},
    }


@app.get('/docs/{name}/markdown-url', summary='Canonical public URL for the raw markdown (profile=clean, the default, or annotated)')
def get_markdown_url(name: str, request: Request, profile: str = 'clean'):
    _require_doc(name, request)
    if profile not in MARKDOWN_PROFILE_PATHS:
        raise HTTPException(
            400, f"Unknown profile '{profile}': one of {', '.join(MARKDOWN_PROFILE_PATHS)}"
        )
    base = str(request.base_url).rstrip('/')
    return {"markdown_url": f"{base}/docs/{name}/{MARKDOWN_PROFILE_PATHS[profile]}"}


@app.get('/docs/{name}/pdf', summary='PDF file (requires INCLUDE_PDFS=true or DEV_MODE=true)')
def get_pdf(name: str, request: Request):
    doc = _require_doc(name, request)
    settings = request.app.state.settings
    if not (settings.dev_mode or settings.include_pdfs):
        raise HTTPException(403, 'PDF access disabled; set INCLUDE_PDFS=true or DEV_MODE=true')
    path = _doc_path(doc, 'pdf_file', settings)
    if not path:
        raise HTTPException(404, 'No PDF available for this document')
    return FileResponse(path, media_type='application/pdf')


# ---------------------------------------------------------------------------
# Graph extractions
# ---------------------------------------------------------------------------

@app.get('/docs/{name}/graphs', summary='List all graph extraction entries')
def list_graphs(name: str, request: Request):
    doc = _require_doc(name, request)
    return doc.get('graph_extractions') or []


@app.get(
    '/docs/{name}/graphs/{model_name}/{chunk_short_name}/turtle',
    summary='RDF/Turtle knowledge graph for a given model and chunk type',
)
def get_graph_turtle(name: str, model_name: str, chunk_short_name: str, request: Request):
    doc = _require_doc(name, request)
    entry = _require_graph_extraction(doc, model_name, chunk_short_name)
    turtle_file = entry.get('turtle_file')
    if not turtle_file:
        raise HTTPException(404, 'This extraction entry has no turtle_file')
    path = request.app.state.settings.docs_base / doc['name'] / turtle_file
    if not path.exists():
        raise HTTPException(404, 'Turtle file not found on disk')
    return FileResponse(path, media_type='text/turtle; charset=utf-8')


@app.get(
    '/docs/{name}/graphs/{model_name}/{chunk_short_name}/setups/{setup_name}',
    summary='Graph viewer setup (YAML) of a graph extraction entry',
)
def get_graph_setup(name: str, model_name: str, chunk_short_name: str, setup_name: str, request: Request):
    doc = _require_doc(name, request)
    entry = _require_graph_extraction(doc, model_name, chunk_short_name)
    setup = next(
        (item for item in (entry.get('graph_setups') or []) if item.get('name') == setup_name),
        None,
    )
    if setup is None:
        raise HTTPException(404, f"No graph setup named '{setup_name}' for this extraction entry")
    path = request.app.state.settings.docs_base / doc['name'] / setup['setup_file']
    if not path.exists():
        raise HTTPException(404, 'Graph setup file not found on disk')
    return FileResponse(path, media_type='application/yaml; charset=utf-8')


@app.get(
    '/docs/{name}/graphs/{model_name}/{chunk_short_name}/chunks',
    summary='Source chunk JSON file for a given model and chunk type',
)
def get_graph_chunk_file(name: str, model_name: str, chunk_short_name: str, request: Request):
    doc = _require_doc(name, request)
    entry = _require_graph_extraction(doc, model_name, chunk_short_name)
    chunk_file = entry.get('chunk_file')
    if not chunk_file:
        raise HTTPException(404, 'This extraction entry has no chunk_file')
    path = request.app.state.settings.docs_base / doc['name'] / chunk_file
    if not path.exists():
        raise HTTPException(404, 'Chunk file not found on disk')
    return FileResponse(path, media_type='application/json; charset=utf-8')


@app.get(
    '/docs/{name}/graphs/{model_name}/{chunk_short_name}/chapters',
    summary='Chapter list derived from chunk metadata, in order of first appearance',
)
def list_chunk_chapters(name: str, model_name: str, chunk_short_name: str, request: Request):
    return get_chapters(_load_chunk_entries(name, model_name, chunk_short_name, request))


@app.get(
    '/docs/{name}/graphs/{model_name}/{chunk_short_name}/entries',
    summary='Parsed chunk entries, optionally those of a reference (its whole subtree)',
)
def get_chunk_entries(
    name: str,
    model_name: str,
    chunk_short_name: str,
    request: Request,
    reference: Optional[str] = None,
):
    # The chunks are told apart by their reference, the one that the converter
    # wrote: the filters by chapter name, paragraph number and sentence number
    # (numbers that the splitters counted themselves) are gone. A caller that still
    # sends one is told, not served the whole list as if it had been applied.
    removed = [
        filter_name for filter_name in ('chapter', 'paragraph', 'sentence')
        if filter_name in request.query_params
    ]
    if removed:
        raise HTTPException(
            400,
            f"The filter(s) {', '.join(removed)} no longer exist: select the chunks "
            "with reference=<positional reference> (e.g. 3.2:5.1, 3.2:5 or 3.2)",
        )
    chunks = _load_chunk_entries(name, model_name, chunk_short_name, request)
    if reference is None:
        return chunks
    # A reference selects its whole subtree (a sub-chapter: its paragraphs and
    # sentences)
    return find_chunks_by_reference(chunks, _parsed_reference(reference))


@app.get(
    '/docs/{name}/graphs/{model_name}/{chunk_short_name}/entries/{index}',
    summary='Single chunk entry by 0-based array index',
)
def get_chunk_entry_by_index(name: str, model_name: str, chunk_short_name: str, index: int, request: Request):
    chunks = _load_chunk_entries(name, model_name, chunk_short_name, request)
    if index < 0 or index >= len(chunks):
        raise HTTPException(404, f'Index {index} out of range (0–{len(chunks) - 1})')
    return chunks[index]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_doc(name: str, request: Request) -> dict:
    doc = request.app.state.catalog_service.find_doc(name)
    if not doc:
        raise HTTPException(404, f"Document '{name}' not found in catalog")
    return doc


def _load_chunk_entries(name: str, model_name: str, chunk_short_name: str, request: Request) -> list[dict]:
    doc = _require_doc(name, request)
    entry = _require_graph_extraction(doc, model_name, chunk_short_name)
    chunk_file = entry.get('chunk_file')
    if not chunk_file:
        raise HTTPException(404, 'This extraction entry has no chunk_file')
    path = request.app.state.settings.docs_base / doc['name'] / chunk_file
    if not path.exists():
        raise HTTPException(404, 'Chunk file not found on disk')
    return load_chunks(path)
