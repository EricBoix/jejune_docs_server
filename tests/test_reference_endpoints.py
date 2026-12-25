"""The docs server answers where a positional reference stands in the clean
markdown, and serves the clean and the annotated markdown."""

import sys
from pathlib import Path

import pytest

# The application is a directory of the Docker context, not an installed package
sys.path.insert(0, str(Path(__file__).parent.parent / 'DockerContext'))

from fastapi.testclient import TestClient
from pdf_to_markdown import OutputProfile

from app.catalog import CatalogService
from app.main import app

ANNOTATED = """\
# Book

## Chapter <!-- ref 1 -->

First sentence. <!-- ref 1:1.1 --> Second one. <!-- ref 1:1.2 -->
"""
DOCUMENT = 'jejune_doc_a_book'


@pytest.fixture
def client(tmp_path, monkeypatch):
    document_directory = tmp_path / 'docs' / DOCUMENT
    (document_directory / 'result_data').mkdir(parents=True)
    (document_directory / 'result_data' / 'book_annotated.md').write_text(ANNOTATED)
    (document_directory / 'result_data' / 'book_clean.md').write_text(
        OutputProfile.CLEAN.strip(ANNOTATED)
    )
    (document_directory / 'manifest.yaml').write_text(
        'title: A book\nslug: a-book\n'
        'markdown_file: result_data/book_annotated.md\n'
        'clean_markdown_file: result_data/book_clean.md\n'
    )
    catalog = tmp_path / 'catalog.yaml'
    catalog.write_text(f'documents:\n  - name: {DOCUMENT}\n    url: ""\n')
    monkeypatch.setenv('DEV_MODE', 'true')
    monkeypatch.setenv('DEV_DOCS_MOUNT', str(tmp_path / 'docs'))
    monkeypatch.setattr(CatalogService, 'CATALOG_PATH', catalog)
    with TestClient(app) as test_client:
        yield test_client


def test_the_range_of_a_sentence(client):
    answer = client.get(f'/docs/{DOCUMENT}/references/1:1.2/range')
    assert answer.status_code == 200
    body = answer.json()
    assert (body['kind'], body['sl'], body['sc'], body['el'], body['ec']) == ('sentence', 5, 17, 5, 28)
    assert len(body['markdown_hash']) == 64


def test_the_range_of_a_header(client):
    body = client.get(f'/docs/{DOCUMENT}/references/1/range').json()
    assert (body['kind'], body['sl'], body['sc'], body['ec']) == ('level', 3, 4, 11)


def test_an_unknown_reference_is_a_404_with_its_reason(client):
    answer = client.get(f'/docs/{DOCUMENT}/references/7:7.7/range')
    assert answer.status_code == 404
    assert '7:7.7' in answer.json()['detail']


def test_text_that_is_no_reference_is_a_400(client):
    assert client.get(f'/docs/{DOCUMENT}/references/03.1/range').status_code == 400


def test_the_position_table_has_every_range(client):
    body = client.get(f'/docs/{DOCUMENT}/position-table').json()
    assert set(body['ranges']) == {'1', '1:1', '1:1.1', '1:1.2'}


def test_a_replaced_clean_file_is_derived_again(client, tmp_path):
    first = client.get(f'/docs/{DOCUMENT}/references/1:1.2/range').json()
    clean = tmp_path / 'docs' / DOCUMENT / 'result_data' / 'book_clean.md'
    clean.write_text('\n' + clean.read_text())
    second = client.get(f'/docs/{DOCUMENT}/references/1:1.2/range').json()
    assert (second['sl'], second['markdown_hash']) != (first['sl'], first['markdown_hash'])
    assert second['sl'] == first['sl'] + 1


def test_the_clean_markdown_is_served_and_the_annotated_one_too(client):
    assert '<!--' not in client.get(f'/docs/{DOCUMENT}/markdown').text
    assert '<!-- ref 1:1.1 -->' in client.get(f'/docs/{DOCUMENT}/markdown/annotated').text
