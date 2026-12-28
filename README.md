# jejune\_docs\_server<!-- omit in toc -->

## Table of content<!-- omit in toc -->

- [Introduction](#introduction)
- [Prerequisites](#prerequisites)
- [Build](#build)
- [Run](#run)
- [Swagger UI](#swagger-ui)
- [API endpoints](#api-endpoints)
- [Health check](#health-check)
- [Development mode](#development-mode)

## Introduction

UI components in the jejune ecosystem need runtime HTTP access to `jejune_doc_*` documents content: markdown files, PDFs, and sentence chunks extracted from source documents. That content
lives in git repositories with no built-in HTTP interface.

`jejune_docs_server` bridges the gap: at image build time it clones the repositories
listed in a catalog, bakes their content into the image, and serves everything — plus
catalog search — over HTTP using FastAPI. The interactive Swagger UI is included for
exploration and debugging.

## Prerequisites

- Docker with Compose v2 (`docker compose`)
- A (jejune) catalog file
- Associated git access tokens (only for a catalog accessing private jejune_doc_* repositories)

### Catalog

A catalog is a YAML file with a list of (jejune) `documents`, each entry containing at minimum `name` and `url` fields (refer to [https://github.com/EricBoix/jejune_cli/jejune_cli/schema/catalog.yaml] for a simplified schema). The catalog content is injected at container build time.

The component builder is responsible for providing the catalog (which is mandatory for building) via the `CATALOG_FILE` environment variable.

#### Defaulting the catalog with jejune\_cli

If you wish to test the component and have no documents catalog at hand generate one with `jejune_cli` with

```bash
jejune catalog sample    # Creates catalog.yaml
```

Then use `jejune_cli` to validate that catalog before building:

```sh
jejune catalog test catalog.yaml
```

### Git credentials

Private repositories are cloned with the BuildKit secret `git_credentials`: a
git-credential-store file holding one path-aware line per private repository
(`https://[username]:[token]@github.com/[owner]/[repository]`).
`jejune_cli` generates it from the `token_file` of each private catalog entry
and removes it once the build is done. Public repositories need nothing.

## Build

Before building assert the catalog is valid (easier with `jejune_cli` but this is another use case).

Set `CATALOG_FILE` to point to your catalog and run:

```sh
CATALOG_FILE=`pwd`/catalog.yaml docker compose build
```

To build with private repositories without `jejune_cli`, point to a credentials file:

```sh
GIT_CREDENTIALS_FILE=/path/to/git-credentials CATALOG_FILE=/path/to/catalog.yaml docker compose build
```

To include PDF files in the image (excluded by default to keep the image small):

```sh
CATALOG_FILE=... INCLUDE_PDFS=true docker compose build
```

## Run

```sh
docker compose up
```

The service is then reachable at <http://localhost:8765>, where a catalog summary landing page
lists every document and the file types available for it.



## Swagger UI

Interactive API documentation is available at:

```text
http://localhost:8765/swagger
```

All endpoints, query parameters, and response schemas are listed and executable there.

## API endpoints

| Method | Path                              | Description                                                           |
|--------|-----------------------------------|-----------------------------------------------------------------------|
| `GET`  | `/`                               | Catalog summary landing page (HTML)                                   |
| `GET`  | `/catalog`                        | List all catalog entries with metadata                                |
| `GET`  | `/catalog/search?q=<term>`        | Case-insensitive substring search across catalog fields               |
| `GET`  | `/docs/{name}/markdown`           | Raw markdown: the clean file if the manifest has one                  |
| `GET`  | `/docs/{name}/markdown/clean`     | The same as `/markdown`                                               |
| `GET`  | `/docs/{name}/markdown/annotated` | Raw markdown with every comment (`markdown_file`)                     |
| `GET`  | `/docs/{name}/markdown-url`       | Canonical public URL of `/markdown` (`?profile=annotated`: that of `/markdown/annotated`; `clean` by default) |
| `GET`  | `/docs/{name}/pdf`                | PDF file (requires `INCLUDE_PDFS=true` or `DEV_MODE=true`)            |
| `GET`  | `/docs/{name}/graphs`             | The knowledge-graph extractions of the document                       |

The routes under `/docs/{name}/graphs/{model}/{chunk}/` serve one extraction:

- `turtle`: the RDF/Turtle knowledge graph (`turtle_file` of the manifest);
- `setups/{setup_name}`: a graph viewer setup;
- `chunks`: the chunk file as it is (JSON);
- `chapters`: the chapter names, in order of first appearance;
- `entries`: the parsed chunks, with their `reference`. `?reference=3.2`
  selects the chunks of that reference and of everything it holds. The chunks
  are told apart by the reference that the converter wrote: the filters
  `chapter`, `paragraph` and `sentence` (numbers that the splitters counted
  themselves) are gone, and a request that still sends one is refused with a
  `400`;
- `entries/{index}`: one parsed chunk, by its 0-based index.

## Health check

Install the check package once (requires `jejune_cli` to be installed):

```sh
pip install -e check/
```

Then probe a running container:

```sh
python -m jejune_docs_server_check status
```

The default port is `8765`. Override with `DOCS_SERVER_PORT`:

```sh
DOCS_SERVER_PORT=9000 python -m jejune_docs_server_check status
```

## Development mode

To iterate without rebuilding the image, mount a local docs tree and enable dev mode
by uncommenting the relevant block in `docker-compose.yml`:

```yaml
environment:
  DEV_MODE: "true"
  DEV_DOCS_MOUNT: /docs-mount
volumes:
  - ${JEJUNE_ROOT_DIR}:/docs-mount:ro
```

In dev mode the service reads documents from `/docs-mount` instead of the baked-in
`/docs` layer, and PDF access is unrestricted regardless of `INCLUDE_PDFS`.

## Position table

The docs server derives, for each document that has both `markdown_file` (the
annotated markdown) and `clean_markdown_file`, a table that tells where each
referenced element stands in the clean markdown (`app/position_table.py`):

- the reference of an element is the one that the converter wrote in a comment
  (`<!-- ref 3.2:5.1 -->`): the table never counts anything itself;
- the clean file is the annotated file without its comments, so the two hold the
  same characters but the white space: the *k*-th character that is not white
  space of one is the *k*-th of the other, which gives each comment its place in
  the clean file. A sentence is what stands between its comment and the previous
  one, a paragraph spans its sentences, a header is its title, a table is its
  rows (its comment stands before it);
- the table is derived on the first request, kept in memory by document, and
  derived again when one of the two files changes (it is keyed by the hash of
  both). The clean file that does not match the annotated one (not the same
  characters) is a `409`.

These endpoints serve it:

- `GET /docs/{name}/references/{reference}/range`: where a positional reference
  (`3.2:5.1`, `3.2:5` or `3.2`) stands, as `{reference, kind, sl, sc, el, ec,
  markdown_hash}`. Lines and columns start at 1, columns are in UTF-16 code units
  (what the editor counts) and the end is the position after the last character.
  `400` when the text is no reference, `404` when no element has it;
- `GET /docs/{name}/position-table`: the whole table (for debugging and tests);
- `GET /docs/{name}/references/{reference}`: the element itself, as
  `{reference, kind, parent, text, page, pdf_page}` (the page where it starts,
  from the page markers: provenance, never part of the reference);
- `POST /docs/{name}/references/ranges` with a JSON list of references: their
  ranges in one call (`null` for a reference that no element has);
- `GET /docs/{name}/graphs/{model}/{chunk}/entries?reference=3.2`: the chunks of
  that reference and of everything it holds (a sub-chapter: its paragraphs and
  sentences), by the `reference` metadata that the splitters write;
- `GET /docs/{name}/markdown/clean`: the same as `/markdown`.

The page, the text and the chapter titles are not in the table: it only answers
"where". The reference is a public contract (see `design_positional_referencing.md`
of pdf-to-markdown).

The tests (`tests/`) need `pytest`, `fastapi`, `httpx`, `pyyaml` and
`pdf-to-markdown`; the Docker image runs Python 3.15 for the same reason.
