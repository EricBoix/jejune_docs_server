import bisect
import hashlib
import re
from array import array
from dataclasses import dataclass
from itertools import compress

from pdf_to_markdown import PageMarker, PositionalReference, ReferenceComment, ReferenceKind


class PositionTableError(ValueError):
    """The clean markdown is not the annotated markdown without its comments."""


@dataclass(frozen=True)
class Range:
    """Where an element stands in the clean markdown, as the editor counts it:
    lines split on \\n and columns in UTF-16 code units, both from 1, the end
    being the position right after the last character (as findRange of the
    markdown browser gives it)."""

    kind: ReferenceKind
    start_line: int
    start_column: int
    end_line: int
    end_column: int
    # The characters of the clean markdown that it covers (Python offsets)
    start_offset: int = 0
    end_offset: int = 0
    # The page where it starts (provenance: never part of the reference)
    page: PageMarker | None = None

    def provenance(self) -> dict:
        if self.page is None:
            return {}
        return {'page': self.page.reader_page_number, 'pdf_page': self.page.pdf_page_number}

    def as_dict(self) -> dict:
        return {
            'kind': self.kind.value,
            'sl': self.start_line,
            'sc': self.start_column,
            'el': self.end_line,
            'ec': self.end_column,
        }


class PositionTable:
    """Where each referenced element of a book stands in its clean markdown.

    It is derived from the annotated and the clean markdown that the converter
    writes, never from the numbering: the reference of an element is the one of
    its comment (see ReferenceComment). The clean markdown is the annotated one
    without its comments (the converter owns that invariant, see OutputProfile),
    so they hold the same characters but the white space: the k-th character
    that is not white space of one is the k-th of the other. A reference comment
    follows its sentence (and its header), so the characters between a comment
    and the one before it are the sentence. A paragraph spans its sentences. The
    comment of a table stands before it.

    A range covers the raw text of the file: soft wrap, window width and font
    change nothing. It does depend on the line breaks that the converter writes.
    """

    COMMENT = re.compile(r'<!--.*?-->')
    # What a header line starts with, before its title
    HEADER_MARK = '# \t'

    def __init__(self, ranges: dict[str, Range], markdown_hash: str, clean: str = '') -> None:
        self.ranges = ranges
        self.clean = clean
        # The hash of the clean markdown that the table describes: a table is
        # refused for any other file
        self.markdown_hash = markdown_hash

    @staticmethod
    def hash_of(markdown: str) -> str:
        return hashlib.sha256(markdown.encode('utf-8')).hexdigest()

    def range_of(self, reference: PositionalReference) -> Range | None:
        return self.ranges.get(reference.text)

    def text_of(self, reference: PositionalReference) -> str | None:
        """The text of the element, as the clean markdown holds it (its line
        breaks too)."""
        found = self.range_of(reference)
        return None if found is None else self.clean[found.start_offset:found.end_offset]

    @classmethod
    def derive(cls, annotated: str, clean: str) -> 'PositionTable':
        non_space_offsets = array('I', compress(
            range(len(clean)), map(_is_not_space, clean)
        ))
        events, page_events = cls._comment_events(annotated, len(non_space_offsets))
        page_counts = [count for count, _ in page_events]
        positions = _Positions(clean)
        spans: dict[str, tuple[int, int, ReferenceKind]] = {}
        sentence_spans: dict[str, tuple[int, int]] = {}
        boundary = 0
        for count, reference in events:
            if reference.kind is ReferenceKind.SENTENCE:
                if count > boundary:
                    start = non_space_offsets[boundary]
                    end = non_space_offsets[count - 1] + 1
                    spans[reference.text] = (start, end, ReferenceKind.SENTENCE)
                    paragraph = reference.parent().text
                    first_start = sentence_spans.get(paragraph, (start, end))[0]
                    sentence_spans[paragraph] = (first_start, end)
                boundary = count
            elif reference.kind is ReferenceKind.LEVEL:
                if count > 0:
                    end = non_space_offsets[count - 1] + 1
                    start = positions.title_start(end, cls.HEADER_MARK)
                    spans[reference.text] = (start, end, ReferenceKind.LEVEL)
                boundary = count
            elif reference.kind is ReferenceKind.PARAGRAPH and count < len(non_space_offsets):
                # A table: its comment stands before it
                start = non_space_offsets[count]
                end = positions.table_end(start)
                spans[reference.text] = (start, end, ReferenceKind.PARAGRAPH)
                boundary = bisect.bisect_left(non_space_offsets, end)
        for paragraph, (start, end) in sentence_spans.items():
            spans[paragraph] = (start, end, ReferenceKind.PARAGRAPH)
        ranges = {}
        for text, (start, end, kind) in spans.items():
            # The page that the last marker before the element tells
            before = bisect.bisect_right(page_counts, bisect.bisect_left(non_space_offsets, start)) - 1
            page = page_events[before][1] if before >= 0 else None
            ranges[text] = positions.range_of(kind, start, end, page)
        return cls(ranges, cls.hash_of(clean), clean)

    @classmethod
    def _comment_events(
        cls, annotated: str, expected_count: int
    ) -> tuple[list[tuple[int, PositionalReference]], list[tuple[int, PageMarker]]]:
        """For each reference comment and each page marker of the annotated
        markdown, the number of characters that are not white space (comments
        apart) before it."""
        events = []
        page_events = []
        count = 0
        position = 0
        for match in cls.COMMENT.finditer(annotated):
            count += _count_non_space(annotated[position:match.start()])
            reference = ReferenceComment.parse(match.group(0))
            if reference is not None:
                events.append((count, reference))
            page = PageMarker.parse(match.group(0))
            if page is not None:
                page_events.append((count, page))
            position = match.end()
        count += _count_non_space(annotated[position:])
        if count != expected_count:
            raise PositionTableError(
                f'The clean markdown has {expected_count} characters that are not '
                f'white space, the annotated one without its comments has {count}: '
                'the clean file is not the annotated file without its comments.'
            )
        return events, page_events


def _is_not_space(character: str) -> bool:
    return not character.isspace()


def _count_non_space(text: str) -> int:
    return len(''.join(text.split()))


def _utf16_length(text: str) -> int:
    return len(text.encode('utf-16-le')) // 2


class _Positions:
    """Offsets of a text as (line, column) positions of an editor."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.line_starts = [0] + [match.end() for match in re.finditer('\n', text)]

    def position_of(self, offset: int) -> tuple[int, int]:
        line = bisect.bisect_right(self.line_starts, offset) - 1
        column = _utf16_length(self.text[self.line_starts[line]:offset])
        return line + 1, column + 1

    def range_of(self, kind: ReferenceKind, start: int, end: int, page: PageMarker | None) -> Range:
        start_line, start_column = self.position_of(start)
        end_line, end_column = self.position_of(end)
        return Range(kind, start_line, start_column, end_line, end_column, start, end, page)

    def title_start(self, end: int, header_mark: str) -> int:
        """The offset where the title of the header line that ends at the given
        offset starts: after the marks of the header."""
        start = self.line_starts[bisect.bisect_right(self.line_starts, end - 1) - 1]
        while start < end and self.text[start] in header_mark:
            start += 1
        return start

    def table_end(self, start: int) -> int:
        """The offset where the table that starts on the line of the given offset
        ends: its first line, then every line that starts with a pipe."""
        line = bisect.bisect_right(self.line_starts, start) - 1
        last = line
        while (
            last + 1 < len(self.line_starts)
            and self._line(last + 1).lstrip().startswith('|')
        ):
            last += 1
        return self.line_starts[last] + len(self._line(last).rstrip())

    def _line(self, index: int) -> str:
        end = (
            self.line_starts[index + 1] - 1
            if index + 1 < len(self.line_starts)
            else len(self.text)
        )
        return self.text[self.line_starts[index]:end]
