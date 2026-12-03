from __future__ import annotations

import pytest

from workorder_mcp.errors import ValidationError
from workorder_mcp.validation import optional_text, required_text


@pytest.mark.parametrize("value", ["\x00", "a\x00b", " \x00 "])
def test_required_text_rejects_nul_characters(value: str) -> None:
    with pytest.raises(ValidationError, match="NUL"):
        required_text("field", value, 100)


@pytest.mark.parametrize("value", ["\x00", "a\x00b", " \x00 "])
def test_optional_text_rejects_nul_characters(value: str) -> None:
    with pytest.raises(ValidationError, match="NUL"):
        optional_text("field", value, 100)


def test_optional_text_still_allows_newlines_and_tabs() -> None:
    value = "line one\nline two\tindented"
    assert optional_text("field", value, 100) == value


def test_page_offset_rejects_values_beyond_sqlite_integer_range() -> None:
    with pytest.raises(ValidationError, match="too large"):
        from workorder_mcp.validation import page_offset

        page_offset(2**63)
