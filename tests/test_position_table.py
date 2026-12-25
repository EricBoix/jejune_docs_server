"""The position table tells where each referenced element stands in the clean
markdown, derived from the annotated one."""

import sys
from pathlib import Path

import pytest

# The application is a directory of the Docker context, not an installed package
sys.path.insert(0, str(Path(__file__).parent.parent / 'DockerContext'))

from pdf_to_markdown import OutputProfile, PositionalReference, ReferenceKind

from app.position_table import PositionTable, PositionTableError

ANNOTATED = """\
# Book

<!-- page reader=1 pdf=1 -->

## Chapter <!-- ref 1 -->

### Sub-chapter <!-- ref 1.1 -->

First sentence. <!-- ref 1.1:1.1 --> Second sentence runs over
two lines. <!-- Converter note: footnote 1 dropped --> <!-- ref 1.1:1.2 -->

<!-- ref 1.1:2 -->
| a | b |
|---|---|
| 1 | 2 |

An emoji \U0001F600 is two units. <!-- ref 1.1:3.1 -->
"""


def derive(annotated: str = ANNOTATED) -> tuple[PositionTable, str]:
    clean = OutputProfile.CLEAN.strip(annotated)
    return PositionTable.derive(annotated, clean), clean


def text_at(clean: str, table: PositionTable, reference: str) -> str:
    """The text of the clean markdown at the range of a reference, read the way
    an editor does (lines from 1, columns from 1 in UTF-16 code units)."""
    found = table.range_of(PositionalReference.parse(reference))
    lines = clean.split('\n')

    def offset(line: int, column: int) -> int:
        before = ''.join(line_text + '\n' for line_text in lines[:line - 1])
        units = lines[line - 1].encode('utf-16-le')[:(column - 1) * 2]
        return len(before) + len(units.decode('utf-16-le'))

    return clean[offset(found.start_line, found.start_column):offset(found.end_line, found.end_column)]


class TestRanges:
    def test_a_sentence_has_its_text_as_range(self):
        table, clean = derive()
        assert text_at(clean, table, '1.1:1.1') == 'First sentence.'

    def test_a_sentence_over_two_lines_is_one_range(self):
        table, clean = derive()
        assert text_at(clean, table, '1.1:1.2').startswith('Second sentence runs over\ntwo')
        assert text_at(clean, table, '1.1:1.2').endswith('lines.')

    def test_the_converter_notes_are_no_part_of_the_range(self):
        table, clean = derive()
        assert 'Converter note' not in text_at(clean, table, '1.1:1.2')

    def test_a_paragraph_spans_its_sentences(self):
        table, clean = derive()
        paragraph = text_at(clean, table, '1.1:1')
        assert paragraph.startswith('First sentence.') and paragraph.endswith('lines.')

    def test_a_header_has_its_title_as_range(self):
        table, clean = derive()
        assert text_at(clean, table, '1.1') == 'Sub-chapter'
        assert text_at(clean, table, '1') == 'Chapter'

    def test_a_table_has_its_rows_as_range(self):
        table, clean = derive()
        assert text_at(clean, table, '1.1:2') == '| a | b |\n|---|---|\n| 1 | 2 |'
        assert table.range_of(PositionalReference.parse('1.1:2')).kind is ReferenceKind.PARAGRAPH

    def test_the_element_after_a_table_does_not_start_in_it(self):
        table, clean = derive()
        assert text_at(clean, table, '1.1:3.1').startswith('An emoji')

    def test_columns_count_utf16_code_units(self):
        table, _ = derive()
        found = table.range_of(PositionalReference.parse('1.1:3.1'))
        # "An emoji " (9) + the emoji (2 units) + " is two units." (14), from 1
        assert (found.start_column, found.end_column) == (1, 1 + 9 + 2 + 14)

    def test_the_book_title_without_comment_is_no_range(self):
        table, _ = derive()
        assert set(table.ranges) == {'1', '1.1', '1.1:1.1', '1.1:1.2', '1.1:1', '1.1:2', '1.1:3.1', '1.1:3'}

    def test_a_reference_that_is_not_in_the_book_has_no_range(self):
        table, _ = derive()
        assert table.range_of(PositionalReference.parse('9.9:9.9')) is None


class TestTheTableAndItsFile:
    def test_the_table_carries_the_hash_of_the_clean_file(self):
        table, clean = derive()
        assert table.markdown_hash == PositionTable.hash_of(clean)

    def test_another_clean_file_is_refused(self):
        clean = OutputProfile.CLEAN.strip(ANNOTATED).replace('Second', 'Third')
        with pytest.raises(PositionTableError):
            PositionTable.derive(ANNOTATED, clean.replace('lines', 'line'))
