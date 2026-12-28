"""The docs server answers where a positional reference stands in the clean
markdown, and serves the clean and the annotated markdown."""

import json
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

<!-- page reader=7 pdf=9 -->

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
        'graph_extractions:\n'
        '  - model_name: m\n    chunk_short_name: Sentences\n'
        '    chunk_file: result_data/chunks.json\n    turtle_file: result_data/x.ttl\n'
    )
    chunks = [
        {'page_content': 'First sentence.', 'metadata': {'h2': 'Chapter', 'reference': '1:1.1'}},
        {'page_content': 'Second one.', 'metadata': {'h2': 'Chapter', 'reference': '1:1.2'}},
        {'page_content': 'Elsewhere.', 'metadata': {'h2': 'Other', 'reference': '2:1.1'}},
        {'page_content': 'No reference.', 'metadata': {'h2': 'Old'}},
    ]
    (document_directory / 'result_data' / 'chunks.json').write_text(json.dumps(chunks))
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


def test_the_element_of_a_reference(client):
    body = client.get(f'/docs/{DOCUMENT}/references/1:1.2').json()
    assert body == {
        'reference': '1:1.2', 'kind': 'sentence', 'parent': '1:1', 'text': 'Second one.',
        'page': 7, 'pdf_page': 9,
    }


def test_the_element_of_an_unknown_reference_is_a_404(client):
    assert client.get(f'/docs/{DOCUMENT}/references/5:5.5').status_code == 404


def test_several_ranges_in_one_call_and_none_for_an_unknown_one(client):
    body = client.post(f'/docs/{DOCUMENT}/references/ranges', json=['1:1.1', '8:8']).json()
    assert body['ranges']['1:1.1']['kind'] == 'sentence'
    assert body['ranges']['8:8'] is None


def test_the_entries_of_a_reference_are_its_whole_subtree(client):
    entries = f'/docs/{DOCUMENT}/graphs/m/Sentences/entries'
    assert [entry['page_content'] for entry in client.get(entries, params={'reference': '1'}).json()] == [
        'First sentence.', 'Second one.']
    assert [entry['page_content'] for entry in client.get(entries, params={'reference': '1:1.2'}).json()] == [
        'Second one.']
    assert client.get(entries, params={'reference': '0'}).status_code == 400


def test_the_clean_markdown_has_its_own_path_too(client):
    assert client.get(f'/docs/{DOCUMENT}/markdown/clean').text == client.get(f'/docs/{DOCUMENT}/markdown').text


def test_the_entries_without_filter_are_all_the_chunks_with_their_reference(client):
    entries = client.get(f'/docs/{DOCUMENT}/graphs/m/Sentences/entries').json()
    assert [entry['reference'] for entry in entries] == ['1:1.1', '1:1.2', '2:1.1', None]
    # (no number that the splitters counted themselves: the reference says it)
    assert set(entries[0]) == {'array_index', 'page_content', 'chapter', 'reference', 'page'}


def test_the_filters_by_name_and_by_number_are_refused_not_ignored(client):
    entries = f'/docs/{DOCUMENT}/graphs/m/Sentences/entries'
    for removed in ('chapter', 'paragraph', 'sentence'):
        answer = client.get(entries, params={removed: '1'})
        assert answer.status_code == 400
        assert removed in answer.json()['detail']
        assert 'reference=' in answer.json()['detail']


def test_the_markdown_url_is_the_clean_one_by_default_and_the_annotated_one_on_request(client):
    base = str(client.base_url).rstrip('/')
    url = f'/docs/{DOCUMENT}/markdown-url'
    assert client.get(url).json() == {'markdown_url': f'{base}/docs/{DOCUMENT}/markdown'}
    assert client.get(url, params={'profile': 'clean'}).json() == client.get(url).json()
    annotated = client.get(url, params={'profile': 'annotated'}).json()['markdown_url']
    assert annotated == f'{base}/docs/{DOCUMENT}/markdown/annotated'
    assert '<!-- ref 1:1.1 -->' in client.get(f'/docs/{DOCUMENT}/markdown/annotated').text


def test_an_unknown_profile_of_the_markdown_url_is_refused(client):
    answer = client.get(f'/docs/{DOCUMENT}/markdown-url', params={'profile': 'markers'})
    assert answer.status_code == 400
    assert 'clean' in answer.json()['detail'] and 'annotated' in answer.json()['detail']
